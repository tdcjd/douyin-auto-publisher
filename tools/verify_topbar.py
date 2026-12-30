# -*- coding: utf-8 -*-
"""
验证顶部栏改造。

跑法（要先起服务：.venv\\Scripts\\pythonw.exe app.py）：
    .venv\\Scripts\\python.exe tools\\verify_topbar.py

测什么：
  · ★ 点「检查更新」-> 弹窗出来、**当前 view 没被切走**、页面**没变空白**
  · 「▶ 运行」在「■ 停止运行」的**左边**
  · 点「▶ 运行」会触发**当前页面**的主操作（捕获阶段拦截取证，不真跑原动作）
  · 设置页没有唯一主操作 -> 按钮置灰 + 点击给提示 + 不瞎点
  · 顶部按钮塞很多个时容器能**横向滚动**
  · 「本次任务运行时间」在**走字**；且 app.js 的轮询真的在校准它
  · 整页 0 个 JS 报错
  · 三主题截图 + 对比度自检（并证明自检本身有效）
"""
import asyncio
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

TMP = ROOT / "data" / "tmp" / "pwtemp"
TMP.mkdir(parents=True, exist_ok=True)
for _k in ("TEMP", "TMP", "TMPDIR"):
    os.environ[_k] = str(TMP)

OUT = ROOT / "data" / "tmp" / "topbar"
OUT.mkdir(parents=True, exist_ok=True)

URL = "http://127.0.0.1:5000/"
results = []


def check(name, cond, extra=""):
    results.append((name, bool(cond), extra))
    print("  [%s] %s %s" % ("OK" if cond else "FAIL", name, extra))
    return bool(cond)


async def new_page(pw, theme="dark", w=1600, h=900, headless=True):
    b = await pw.chromium.launch(channel="chrome", headless=headless)
    ctx = await b.new_context(viewport={"width": w, "height": h})
    pg = await ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)[:200]))
    pg.on("console", lambda m: errs.append("console.error: " + m.text[:160])
          if m.type == "error" else None)
    await pg.add_init_script(
        "try{localStorage.setItem('dsh_theme',%r)}catch(e){}" % theme)
    await pg.goto(URL, wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(4)
    return b, pg, errs


VIEWS = ["chat", "video", "console", "picks", "pipeline", "settings"]


async def active_view(pg):
    return await pg.evaluate(
        """() => {
             const b = document.querySelector('.view.is-active');
             if (!b) return '';
             const m = (String(b.className)||'').match(/view-([a-z]+)/);
             return m ? m[1] : '';
           }""")


async def visible_content(pg):
    """页面上有没有肉眼可见的内容（判断"变空白"）"""
    return await pg.evaluate(
        """() => {
             const a = document.querySelector('.view.is-active');
             if (!a) return 0;
             const r = a.getBoundingClientRect();
             if (r.width < 4 || r.height < 4) return 0;
             // 有非空文字 或 至少一个可见的控件
             const t = (a.innerText || '').trim();
             const ctl = [...a.querySelectorAll('button,input,select,textarea,img')]
               .filter((e) => { const q = e.getBoundingClientRect();
                                return q.width > 2 && q.height > 2; }).length;
             return (t.length > 0 ? 1 : 0) + ctl;
           }""")


async def main():
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        # ==================== ① 核心：检查更新不再切页 / 不变空白 ====================
        print()
        print("=" * 62)
        print("① 点「检查更新」-> 弹窗 + 不切 view + 不变空白（本次核心 bug）")
        print("=" * 62)
        b, pg, errs = await new_page(pw)

        # 先切到「选品」页，再点检查更新 —— 这样能看出 view 有没有被切走
        await pg.evaluate("() => window.switchView('picks')")
        await asyncio.sleep(1)
        v_before = await active_view(pg)
        content_before = await visible_content(pg)
        print("  点击前 view=%s 可见内容量=%s" % (v_before, content_before))

        # 看看是否真的绑上了（update.js 认 id）
        bound = await pg.evaluate(
            "() => !!document.getElementById('btnTopUpdate')")
        check("顶部「检查更新」按钮存在", bound)

        cls = await pg.evaluate(
            "() => (document.getElementById('btnTopUpdate').className||'').toString()")
        check("它**不再**带 nav-btn（否则会被当成切页）",
              "nav-btn" not in cls, "class=%r" % cls)
        check("它也不带 data-view",
              not await pg.evaluate(
                  "() => !!document.getElementById('btnTopUpdate').dataset.view"))

        await pg.click("#btnTopUpdate")
        await asyncio.sleep(2.5)

        v_after = await active_view(pg)
        content_after = await visible_content(pg)
        modal_on = await pg.evaluate(
            "() => { const m = document.getElementById('updMask');"
            " return !!(m && m.classList.contains('on')); }")
        modal_txt = await pg.evaluate(
            "() => { const m = document.getElementById('updMask');"
            " return m && m.classList.contains('on')"
            " ? (m.innerText||'').trim().replace(/\\s+/g,' ').slice(0,90) : ''; }")

        check("★ 弹窗出来了", modal_on, "内容=%r" % modal_txt)
        check("★ 当前 view 没被切走", v_after == v_before,
              "%s -> %s" % (v_before, v_after))
        check("★ 页面没变空白", content_after > 0 and v_after != "",
              "可见内容量=%s（点击前 %s）" % (content_after, content_before))
        check("弹窗有内容（不是空壳）", len(modal_txt) > 4, modal_txt[:60])

        await pg.screenshot(path=str(OUT / "01_update_modal.png"))

        # ==================== ② 运行在停止运行的左边 ====================
        print()
        print("=" * 62)
        print("② 「▶ 运行」在「■ 停止运行」左边")
        print("=" * 62)
        await pg.evaluate("() => { const m=document.getElementById('updMask');"
                          " if(m) m.classList.remove('on'); }")
        pos = await pg.evaluate(
            """() => {
                 const r = document.getElementById('btnTopRun');
                 const s = document.getElementById('btnTopStop');
                 const f = document.getElementById('btnForceStop');
                 return {
                   run:  r ? Math.round(r.getBoundingClientRect().left) : null,
                   stop: s ? Math.round(s.getBoundingClientRect().left) : null,
                   force: f ? Math.round(f.getBoundingClientRect().left) : null,
                   runTxt: r ? (r.innerText||'').trim() : '',
                   stopTxt: s ? (s.innerText||'').trim() : '',
                 };
               }""")
        print("  %s" % pos)
        check("运行 / 停止运行 两个按钮都在",
              pos["run"] is not None and pos["stop"] is not None)
        check("运行的 left < 停止运行的 left", pos["run"] < pos["stop"],
              "%s < %s" % (pos["run"], pos["stop"]))
        check("两个按钮文字对", "运行" in pos["runTxt"] and "停止运行" in pos["stopTxt"],
              "%r / %r" % (pos["runTxt"], pos["stopTxt"]))

        # ==================== ③ 点运行 -> 触发当前页主操作 ====================
        print()
        print("=" * 62)
        print("③ 点「运行」触发**当前页面**的主操作")
        print("=" * 62)
        MAP = [("pipeline", "btnPipeGo"), ("picks", "btnPickRun"),
               ("chat", "btnSend"), ("video", "btnGenerate"),
               ("console", "btnPublish")]
        for view, target in MAP:
            await pg.evaluate("(v) => window.switchView(v)", view)
            await asyncio.sleep(1.1)
            # 目标按钮自己是不是禁用（比如控制台没选素材时「发布」就是禁用的）
            tgt_disabled = await pg.evaluate(
                "(t) => { const b = document.getElementById(t);"
                " return !!(b && b.disabled); }", target)
            # 在**父级**捕获阶段装拦截器：它比目标按钮自己的处理器先跑，
            # 所以能记录到"被点了"，而原来的动作不会真的执行。
            await pg.evaluate(
                """(tid) => {
                     const box = document.querySelector('.view.is-active');
                     if (box) box.__dshHit = 0;
                     if (window.__dshCap) {
                       document.removeEventListener('click', window.__dshCap, true);
                     }
                     window.__dshCap = (e) => {
                       if (e.target && e.target.id === tid) {
                         const a = document.querySelector('.view.is-active');
                         if (a) a.__dshHit = (a.__dshHit || 0) + 1;
                         e.stopPropagation();
                         e.preventDefault();
                       }
                     };
                     document.addEventListener('click', window.__dshCap, true);
                   }""", target)
            tip = await pg.evaluate(
                "() => document.getElementById('btnTopRun').title")
            await pg.click("#btnTopRun")
            await asyncio.sleep(0.6)
            hit = await pg.evaluate(
                "() => { const a = document.querySelector('.view.is-active');"
                " return (a && a.__dshHit) || 0; }")
            off = await pg.evaluate(
                "() => document.getElementById('btnTopRun')"
                ".classList.contains('is-off')")
            if tgt_disabled:
                # 目标按钮本身禁用 -> 顶部就该置灰、点了给提示、**绝不转发点击**
                check("[%s] %s 本身禁用 -> 顶部置灰 + 只给提示不瞎点" % (view, target),
                      off and hit == 0 and "禁用" in tip,
                      "命中=%s 置灰=%s 提示=%r" % (hit, off, tip[:46]))
            else:
                check("[%s] 点运行 -> 点了 %s" % (view, target), hit == 1,
                      "命中=%s 置灰=%s 提示=%r" % (hit, off, tip[:46]))
            await pg.evaluate(
                "() => { if (window.__dshCap)"
                " document.removeEventListener('click', window.__dshCap, true); }")

        # ==================== ④ 设置页：没有主操作 -> 置灰 + 提示 ====================
        print()
        print("=" * 62)
        print("④ 设置页没有唯一主操作 -> 置灰 + 点了给提示 + 不瞎点")
        print("=" * 62)
        await pg.evaluate("() => window.switchView('settings')")
        await asyncio.sleep(1.4)
        st = await pg.evaluate(
            """() => {
                 const r = document.getElementById('btnTopRun');
                 return { off: r.classList.contains('is-off'), title: r.title };
               }""")
        view_before_click = await active_view(pg)
        await pg.click("#btnTopRun")
        await asyncio.sleep(0.6)
        toast_txt = await pg.evaluate(
            """() => { const t = document.getElementById('toasts');
                       return t ? (t.innerText||'').trim().replace(/\\s+/g,' ') : ''; }""")
        view_after_click = await active_view(pg)
        check("设置页运行按钮置灰", st["off"], "title=%r" % st["title"][:54])
        check("提示说明当前页没有可运行的操作",
              "没有可运行的操作" in st["title"] or "没有可运行的操作" in toast_txt,
              "title=%r toast=%r" % (st["title"][:40], toast_txt[:60]))
        check("点了**没有**切页", view_after_click == view_before_click,
              "%s -> %s" % (view_before_click, view_after_click))

        # ==================== ⑤ 顶部按钮多了能横向滚动 ====================
        print()
        print("=" * 62)
        print("⑤ 顶部按钮塞很多个 -> 容器能横向滚动")
        print("=" * 62)
        await pg.evaluate("() => window.switchView('chat')")
        await asyncio.sleep(0.8)
        sc = await pg.evaluate(
            """() => {
                 const box = document.getElementById('navScroll');
                 if (!box) return null;
                 for (let i = 0; i < 16; i++) {
                   const b = document.createElement('button');
                   b.className = 'nav-btn';
                   b.textContent = '压力测试按钮' + (i + 1);
                   box.appendChild(b);
                 }
                 const cs = getComputedStyle(box);
                 return { sw: box.scrollWidth, cw: box.clientWidth,
                          ox: cs.overflowX, wrap: cs.flexWrap,
                          maxLeft: box.scrollWidth - box.clientWidth };
               }""")
        print("  scrollWidth=%s clientWidth=%s overflowX=%s wrap=%s"
              % (sc["sw"], sc["cw"], sc["ox"], sc["wrap"]))
        check("容器确实是 overflow-x:auto", sc["ox"] == "auto", sc["ox"])
        check("按钮不换行（flex-wrap:nowrap）", sc["wrap"] == "nowrap", sc["wrap"])
        check("按钮多了确实溢出（能滚）", sc["sw"] > sc["cw"] + 10,
              "%s > %s" % (sc["sw"], sc["cw"]))
        moved = await pg.evaluate(
            """async () => { const box = document.getElementById('navScroll');
                       box.scrollLeft = 300;
                       // ⚠ CSS 里是 scroll-behavior:smooth，赋值后会**动画**过去，
                       //    立刻读会得到 0（测试脚本第一版就栽在这），所以等一下再读。
                       await new Promise((r) => setTimeout(r, 700));
                       return Math.round(box.scrollLeft); }""")
        check("真的滚得动（scrollLeft 能变）", moved > 50, "scrollLeft=%s" % moved)

        # 按钮有没有被压扁（每个都保持原宽）
        squashed = await pg.evaluate(
            """() => { const box = document.getElementById('navScroll');
                       const bs = [...box.querySelectorAll('button')];
                       return bs.filter((b) => b.getBoundingClientRect().width < 40).length; }""")
        check("按钮没被压扁", squashed == 0, "被压扁的个数=%s" % squashed)

        # ==================== ⑥ 运行时间在走字 ====================
        print()
        print("=" * 62)
        print("⑥ 本次任务运行时间：走字 + 真的被轮询校准")
        print("=" * 62)
        # (a) app.js 的 tick 真的会调 TOPBAR.sync
        hooked = await pg.evaluate(
            """() => { window.__syncCalls = 0;
                       const o = window.TOPBAR.sync;
                       window.TOPBAR.sync = function () {
                         window.__syncCalls++; return o.apply(this, arguments); };
                       return typeof o === 'function'; }""")
        check("TOPBAR.sync 存在", hooked)
        await asyncio.sleep(4.0)          # 轮询是 1.2 秒一次，等够两轮
        calls = await pg.evaluate("() => window.__syncCalls || 0")
        check("app.js 的轮询真的在调它（>=2 次）", calls >= 2, "调用 %s 次" % calls)

        # (b) 喂一个"正在跑"的任务 -> 应该显示并且走字
        #     ⚠ 隔离真实轮询：app.js 每 1.2 秒会用**真实**的空 jobs 调一次 sync，
        #       会把我的假任务冲掉（第一版就是被冲掉才一直显示 ⏱ —）。
        #       这里把真实轮询丢掉、只放我这一次进去 —— 测的是**显示+走字**这段逻辑，
        #       而"轮询真的会调它"上一项已经单独证明过了。
        await pg.evaluate(
            """() => {
                 window.__realSync = window.TOPBAR.sync;
                 window.TOPBAR.sync = function (jobs, st) {
                   if (jobs && jobs.length && jobs[0] && jobs[0].id === 'FAKE') {
                     return window.__realSync(jobs, st);
                   }
                   /* 真实轮询（空 jobs）丢掉，别冲掉假任务 */
                 };
               }""")
        t1 = await pg.evaluate(
            """() => { const now = Math.floor(Date.now() / 1000);
                       window.TOPBAR.sync([{status:'running', id:'FAKE',
                                            created_at: now - 65, finished_at: 0}], now);
                       return 1; }""")
        # ⚠ 显示是 setInterval 每 1 秒画的，喂完**要等一拍**才画出来（立刻读会拿到 ⏱ —）
        await asyncio.sleep(1.2)
        t1 = await pg.evaluate(
            "() => document.getElementById('pillElapsed').textContent")
        await asyncio.sleep(2.4)
        t2 = await pg.evaluate(
            "() => document.getElementById('pillElapsed').textContent")
        print("  %r -> %r" % (t1, t2))

        def secs(s):
            p = s.replace("⏱", "").strip().split(":")
            try:
                return int(p[0]) * 3600 + int(p[1]) * 60 + int(p[2])
            except Exception:
                return -1

        check("显示成 00:01:0x 的样子", secs(t1) >= 60, t1)
        check("★ 2 秒后变大了（在走字）", secs(t2) > secs(t1),
              "%s -> %s" % (secs(t1), secs(t2)))
        check("走字速度正常（2 秒内涨 1~4 秒）", 0 < secs(t2) - secs(t1) <= 4,
              "涨了 %s 秒" % (secs(t2) - secs(t1)))

        # (c) 没有任务时的样子
        none_txt = await pg.evaluate(
            """() => { window.TOPBAR.sync([], Math.floor(Date.now()/1000));
                       return document.getElementById('pillElapsed').textContent; }""")
        check("没有运行时也有明确显示", len(none_txt.strip()) > 1, none_txt)

        errs_real = [e for e in errs if "favicon" not in e.lower()]
        check("整页 0 个 JS 报错", not errs_real, str(errs_real[:3]))
        await b.close()

        # ==================== ⑦ 三主题截图 + 对比度 ====================
        print()
        print("=" * 62)
        print("⑦ 三主题外观 + 对比度自检（并证明自检有效）")
        print("=" * 62)
        import verify_picks_ui as V

        for theme in ("dark", "light", "sepia"):
            b2, pg2, _ = await new_page(pw, theme=theme, w=1600, h=220)
            await asyncio.sleep(1.0)
            await pg2.screenshot(path=str(OUT / ("03_theme_%s.png" % theme)),
                                 clip={"x": 0, "y": 0, "width": 1600, "height": 130})
            for sel, label in (("#btnTopUpdate", "检查更新"),
                               ("#btnTopRun", "运行"),
                               ("#btnTopStop", "停止运行"),
                               ("#pillElapsed", "运行时间")):
                try:
                    # eff_colors 返回的是**字典**（fg/bg/size/weight/...），不是元组
                    d = await V.eff_colors(pg2, sel)
                    fg = V.parse_rgb(d["fg"])
                    bg = V.parse_rgb(d["bg"])
                    ratio = V.contrast(fg, bg)
                    ok = ratio >= 4.5
                    check("[%s] %s 对比度 %.2f >= 4.5" % (theme, label, ratio),
                          ok, "%s on %s" % (d["fg"], d["bg"]))
                except Exception as exc:
                    check("[%s] %s 对比度可测" % (theme, label), False, str(exc)[:80])
            await b2.close()

        # 自检有效性：故意塞一个低对比度
        b3, pg3, _ = await new_page(pw)
        await pg3.evaluate(
            """() => { const e = document.getElementById('btnTopRun');
                       e.style.transition = 'none';   /* 否则量到的是过渡前的旧值 */
                       e.style.color = '#0b0e14';
                       e.style.background = '#0a0c10';
                       e.style.filter = 'none'; }""")
        # ⚠ .btn-run 上有 transition:all .15s —— 设完样式**必须等一下**再量，
        #    否则 getComputedStyle 给的还是过渡开始前的颜色（第一版就栽在这，量出 4.87）。
        await asyncio.sleep(0.5)
        d = await V.eff_colors(pg3, "#btnTopRun")
        bad = V.contrast(V.parse_rgb(d["fg"]), V.parse_rgb(d["bg"]))
        check("故意塞低对比度后，自检报出的数字确实很低（自检有效）",
              bad < 2.0, "ratio=%.2f  %s on %s" % (bad, d["fg"], d["bg"]))
        await b3.close()

        # ==================== ⑧ 滚动条可见性（要 headed）====================
        print()
        print("=" * 62)
        print("⑧ 滚动条可见性（headed，headless 是 overlay 量不准）")
        print("=" * 62)
        b4, pg4, _ = await new_page(pw, headless=False, w=1280, h=800)
        await pg4.evaluate(
            """() => { const box = document.getElementById('navScroll');
                       for (let i = 0; i < 16; i++) {
                         const b = document.createElement('button');
                         b.className = 'nav-btn'; b.textContent = '压力' + i;
                         box.appendChild(b);
                       } }""")
        await asyncio.sleep(0.5)
        sb = await pg4.evaluate(
            """() => { const box = document.getElementById('navScroll');
                       const h = box.offsetHeight - box.clientHeight;
                       return { sbH: h, sw: box.scrollWidth, cw: box.clientWidth }; }""")
        print("  滚动条占位高度=%s  scrollWidth=%s clientWidth=%s"
              % (sb["sbH"], sb["sw"], sb["cw"]))
        check("headed 下滚动条真的占了位置（看得见）", sb["sbH"] >= 2,
              "占 %s px" % sb["sbH"])
        await pg4.screenshot(path=str(OUT / "04_scroll_headed.png"),
                             clip={"x": 0, "y": 0, "width": 1280, "height": 130})
        await b4.close()

    # ==================== 汇总 ====================
    fails = [n for n, c, _ in results if not c]
    print()
    print("=" * 62)
    print(" 通过 %d/%d" % (len(results) - len(fails), len(results)))
    if fails:
        print(" 失败项：")
        for f in fails:
            print("   ✗ " + f)
    print(" 截图目录:", OUT)
    print("=" * 62)
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
