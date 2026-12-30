# -*- coding: utf-8 -*-
"""
新加元素的对比度自检（三主题）。

⚠ 两个坑（之前踩过，这里一开始就避开）：
  ① 半透明背景要**逐层 alpha 合成**再算对比度 —— 直接把 rgba(...) 当背景色
     会算出假失败（真实值往往好得多）。
  ② headless Chrome 的部分渲染和真实窗口不同，滚动条尤其明显；
     对比度不受影响，但为了跟实际一致，这里仍然用有头模式跑。
"""
import asyncio
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
_TMP = ROOT / "data" / "tmp" / "pwtemp"
_TMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = str(_TMP)
os.environ["TMP"] = str(_TMP)
os.environ["TMPDIR"] = str(_TMP)

# 在页面里算对比度：把前景和背景逐层合成，再按 WCAG 公式算比值
JS = r"""
(sel) => {
  // ---- 颜色解析 + 逐层合成 ----
  function parse(c) {
    const m = String(c).match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(',').map((x) => parseFloat(x));
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  }
  function over(fg, bg) {           // fg 叠在 bg 上
    const a = fg.a;
    return { r: fg.r * a + bg.r * (1 - a),
             g: fg.g * a + bg.g * (1 - a),
             b: fg.b * a + bg.b * (1 - a), a: 1 };
  }
  function lum(c) {
    const f = (v) => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  }
  function ratio(a, b) {
    const l1 = lum(a), l2 = lum(b);
    const hi = Math.max(l1, l2), lo = Math.min(l1, l2);
    return (hi + 0.05) / (lo + 0.05);
  }
  // 从元素往上找到"真正不透明的背景"（沿途逐层合成）
  function bgOf(el) {
    let acc = null;
    let node = el;
    while (node && node !== document.documentElement) {
      const c = parse(getComputedStyle(node).backgroundColor);
      if (c && c.a > 0) acc = acc ? over(acc, c) : c;
      if (acc && acc.a >= 0.999) break;
      node = node.parentElement;
    }
    if (!acc) acc = { r: 255, g: 255, b: 255, a: 1 };
    if (acc.a < 0.999) acc = over(acc, { r: 255, g: 255, b: 255, a: 1 });
    return acc;
  }

  const out = [];
  document.querySelectorAll(sel).forEach((el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return;
    // ⚠ input / textarea 没有 innerText，文字得从 .value 取 ——
    //   只看 innerText 的话，输入框会被当成"没文字"直接跳过（踩过）
    const isField = (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' ||
                     el.tagName === 'SELECT');
    const txt = (isField ? String(el.value || '') : (el.innerText || '')).trim();
    if (!txt) {
      // 输入框就算没填字，边框/背景也要能看清；用 placeholder 当样本
      if (!isField) return;
    }
    // 只要叶子（免得父元素把子元素的文字也算一遍）
    if (!isField && el.querySelector('*') && el.children.length &&
        Array.from(el.children).some((c) => (c.innerText || '').trim())) return;
    const fg = parse(st.color);
    if (!fg) return;
    const bg = bgOf(el);
    const f = over(fg, bg);
    const size = parseFloat(st.fontSize) || 14;
    const bold = (parseInt(st.fontWeight, 10) || 400) >= 700;
    // WCAG：大字号 = >=18.66px，或 >=14px 且加粗
    const large = size >= 18.66 || (size >= 14 && bold);
    const need = large ? 3.0 : 4.5;
    const cr = ratio(f, bg);
    out.push({
      text: txt.slice(0, 24), size: Math.round(size * 10) / 10, large: large,
      need: need, ratio: Math.round(cr * 100) / 100, pass: cr >= need - 0.01,
    });
  });
  return out;
}
"""

SELS = [
    ("选品-个数输入", ".pick-bar .pick-top", "value"),
    ("脸图标题", ".pipe-img-head", None),
    ("脸图槽提示", ".pipe-img-slot .field-tip", None),
    ("脸图状态", ".pipe-img-status", None),
    ("缩略图占位字", ".pipe-img-holder", None),
    ("选择图片按钮", ".pipe-img-pick", None),
    ("移除按钮", ".pipe-img-x", None),
]

PASS, FAIL = [], []


async def main():
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        # 有头模式：跟用户实际看到的一致
        b = await pw.chromium.launch(channel="chrome", headless=False)
        page = await b.new_page(viewport={"width": 1440, "height": 1000})
        await page.goto("http://127.0.0.1:5000/", wait_until="domcontentloaded")
        await asyncio.sleep(2.5)

        # 一键成片：确保有组、并让"移除按钮"露出来（它默认是 hidden 的）
        await page.click('[data-view="pipeline"]')
        await asyncio.sleep(1.2)
        await page.evaluate("""() => {
          const g = window.PIPELINE.groups();
          if (g.length < 1) window.PIPELINE.addGroup();
          // 假装已经选过图，让缩略图/✕/状态都显示出来
          window.PIPELINE.setGroup(0, {face_image: 'x.png', face_name: 'a.png',
                                       face_url: '', face_size: '3.2 MB',
                                       bg_image: 'y.png', bg_name: 'b.png',
                                       bg_url: '', bg_size: '1.1 MB'});
        }""")
        await asyncio.sleep(0.8)
        # setGroup 会 refreshSelects，但影像块的显隐要手动 sync —— 点一下输入触发
        await page.evaluate("""() => {
          document.querySelectorAll('.pipe-img-field [data-img-clear]')
            .forEach((x) => x.classList.remove('hidden'));
        }""")
        await asyncio.sleep(0.4)

        for theme in ("dark", "light", "sepia"):
            await page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)",
                                theme)
            await asyncio.sleep(0.5)
            print()
            print("  ===== 主题 %s =====" % theme)
            for label, sel, _ in SELS:
                # ⚠ 元素得在当前可见的视图里才采得到 ——
                #   「个数输入框」在选品页，「图片块」在一键成片页，要来回切
                want_picks = sel.startswith(".pick-bar")
                await page.click('[data-view="%s"]' % ("picks" if want_picks else "pipeline"))
                await asyncio.sleep(0.55)
                try:
                    rows = await page.evaluate(JS, sel)
                except Exception as exc:
                    print("    %-16s 采样失败 %s" % (label, str(exc)[:50]))
                    continue
                if not rows:
                    print("    %-16s （这个主题下没采到可见元素）" % label)
                    continue
                worst = min(rows, key=lambda x: x["ratio"])
                flag = "OK  " if worst["pass"] else "FAIL"
                print("    [%s] %-14s 最低 %5.2f (需 %.1f) 字号%.1f %s  %r"
                      % (flag, label, worst["ratio"], worst["need"],
                         worst["size"], "大" if worst["large"] else "小",
                         worst["text"]))
                (PASS if worst["pass"] else FAIL).append("%s/%s" % (theme, label))
            # 选品页的红框态也要量一下（那是"填错了"时的样子）
            await page.click('[data-view="picks"]')
            await asyncio.sleep(0.5)
            await page.evaluate("""() => {
              const e = document.getElementById('pickTop');
              e.value = 'abc';
              e.dispatchEvent(new Event('input', {bubbles: true}));
            }""")
            await asyncio.sleep(0.35)
            rows = await page.evaluate(JS, ".pick-bar .pick-top.is-bad")
            if rows:
                worst = min(rows, key=lambda x: x["ratio"])
                print("    [%s] %-14s 最低 %5.2f (需 %.1f)  %r"
                      % ("OK  " if worst["pass"] else "FAIL", "个数输入(填错态)",
                         worst["ratio"], worst["need"], worst["text"]))
                (PASS if worst["pass"] else FAIL).append("%s/个数输入填错态" % theme)
            await page.evaluate("""() => {
              const e = document.getElementById('pickTop');
              e.value = '20';
              e.dispatchEvent(new Event('input', {bubbles: true}));
            }""")
            await page.click('[data-view="pipeline"]')
            await asyncio.sleep(0.5)

        # ---- 验证自检本身有效：故意塞一个低对比度元素，看能不能抓到 ----
        print()
        print("  ===== 验证自检本身有效 =====")
        await page.evaluate("""() => {
          const d = document.createElement('div');
          d.id = '__bad_contrast_probe';
          d.className = 'pipe-img-head';
          d.style.color = '#dbe4ef';
          d.style.background = '#ffffff';
          d.style.fontSize = '13px';
          d.textContent = '故意低对比度';
          document.body.appendChild(d);
        }""")
        await asyncio.sleep(0.4)
        rows = await page.evaluate(JS, "#__bad_contrast_probe")
        got = rows and not rows[0]["pass"]
        print("    故意塞 #dbe4ef 压白底 -> 比值 %.2f，自检判定 %s"
              % (rows[0]["ratio"] if rows else -1,
                 "不达标(抓到了)" if got else "达标(漏报!)"))
        (PASS if got else FAIL).append("自检有效性")
        await page.evaluate("() => { const e = document.getElementById('__bad_contrast_probe');"
                            " if (e) e.remove(); }")

        await b.close()

    print()
    print("=" * 60)
    print("对比度：通过 %d，失败 %d" % (len(PASS), len(FAIL)))
    for f in FAIL:
        print("   ✗", f)
    print("=" * 60)
    return 0 if not FAIL else 1


sys.exit(asyncio.run(main()))
