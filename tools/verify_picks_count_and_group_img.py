# -*- coding: utf-8 -*-
"""
验证两件前端改动：
  ① 选品「抓多少个」可以自己填（非法输入要拦下且不发请求）
  ② 一键成片每组两个图片上传按钮（脸图 / 背景图），两组互不串

跑法（要先起服务）：
    .venv\\Scripts\\python.exe tools\\verify_picks_count_and_group_img.py
"""
import asyncio
import base64
import json
import os
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ⚠ 必须先于 playwright 把 TEMP 指到一个**可写的**目录。
# 这台机器上子进程继承不到系统 TEMP，Playwright 又硬要用它来建
# playwright-artifacts-XXXX，结果 `EPERM: mkdtemp` 直接起不来浏览器。
_TMP = ROOT / "data" / "tmp" / "pwtemp"
_TMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = str(_TMP)
os.environ["TMP"] = str(_TMP)
os.environ["TMPDIR"] = str(_TMP)

OUT = ROOT / "data" / "tmp" / "group_img"
OUT.mkdir(parents=True, exist_ok=True)

# 一张 8x8 的真 PNG（base64），用来当"用户上传的图"
PNG_B64 = ("iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAYAAADED76LAAAAJUlEQVR4nGP8"
           "//8/AzGAiShVI1YhCwMDAwMTUSpHFMLQRJTCUAUAeGQDA6dKZ8YAAAAASUVORK5CYII=")
PNG_A = ROOT / "data" / "tmp" / "_face_test.png"
PNG_B = ROOT / "data" / "tmp" / "_bg_test.png"
PNG_A.write_bytes(base64.b64decode(PNG_B64))
PNG_B.write_bytes(base64.b64decode(PNG_B64))

PASS = []
FAIL = []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print("  %s %s%s" % ("[OK]  " if cond else "[FAIL]", name,
                         ("  " + str(extra)) if extra else ""))


async def main():
    from playwright.async_api import async_playwright

    base = "http://127.0.0.1:5000/"
    async with async_playwright() as pw:
        b = await pw.chromium.launch(channel="chrome", headless=True)
        ctx = await b.new_context(viewport={"width": 1440, "height": 1000})
        page = await ctx.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append("PAGEERROR: " + str(e)))
        page.on("console",
                lambda m: errs.append("CONSOLE: " + m.text) if m.type == "error" else None)

        # 记录所有请求（用来证明"拦下了没发请求"）
        reqs = []
        page.on("request", lambda r: reqs.append({
            "url": r.url, "method": r.method,
            "body": (r.post_data or "")[:2000],
        }))

        await page.goto(base, wait_until="domcontentloaded")
        await asyncio.sleep(3)

        def posted(pathpart):
            return [r for r in reqs if pathpart in r["url"] and r["method"] == "POST"]

        # ==================================================================
        print()
        print("=" * 68)
        print("① 选品「抓多少个」可以自己填")
        print("=" * 68)
        await page.click('[data-view="picks"]')
        await asyncio.sleep(1.2)

        # 控件类型
        info = await page.evaluate("""() => {
          const e = document.getElementById('pickTop');
          const dl = document.getElementById('pickTopList');
          return e ? {tag: e.tagName, type: e.type, value: e.value,
                      htmlDefault: e.getAttribute('value'),
                      inputmode: e.getAttribute('inputmode'),
                      hasList: !!dl,
                      opts: dl ? dl.querySelectorAll('option').length : 0} : null;
        }""")
        print("    控件:", info)
        ok("pickTop 是 input（不再是不能输入的 select）",
           info and info["tag"] == "INPUT")
        # ⚠ 刻意用 text 不用 number：number 在填了 abc 时会把 value 悄悄清空，
        #   前端就分不清"没填"和"填错了"
        ok("用 type=text（这样才能拿到非法输入并明确报错）",
           info and info["type"] == "text", info["type"] if info else None)
        ok("带 inputmode=numeric（手机上弹数字键盘）",
           info and info["inputmode"] == "numeric")
        ok("保留了常用值建议（datalist）", info and info["hasList"] and info["opts"] >= 4)
        # 页面上写死的默认值。注意：如果之前存过定时设置，renderSched 会把
        # 保存的值回填进来 —— 那是**正常行为**，所以查 HTML 上的默认值。
        ok("HTML 上的默认值是 20", info and info["htmlDefault"] == "20",
           info["htmlDefault"] if info else None)

        # ⚠ 宽度回归：这个框是 type=text，会被已有的
        #   `.pick-bar input[type="text"]{flex:1 1 240px}` 命中 ——
        #   如果我的规则特异性不够，它会被拉满一整行（截图里看到过）。
        #   加个宽度断言钉住：必须是个窄框（90~140px），不能占满。
        geo = await page.evaluate("""() => {
          const e = document.getElementById('pickTop');
          const r = e.getBoundingClientRect();
          const bar = document.querySelector('.pick-bar').getBoundingClientRect();
          return {w: Math.round(r.width), barW: Math.round(bar.width),
                  flex: getComputedStyle(e).flexGrow};
        }""")
        print("    宽度:", geo)
        ok("个数框是窄框（没被 flex:1 拉满一整行）",
           90 <= geo["w"] <= 150, geo["w"])
        ok("个数框只占工具条的一小部分",
           geo["w"] < geo["barW"] * 0.3, "%.0f%%" % (100 * geo["w"] / geo["barW"]))

        # 面板接口打桩，方便看请求体
        await ctx.route("**/api/picks/run", lambda route: asyncio.ensure_future(
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True, "message": "已开始抓取(测试)"}))))

        await page.fill("#pickPrompt", "女童秋装")

        async def try_count(val, label):
            reqs.clear()
            await page.evaluate("""(v) => {
              const e = document.getElementById('pickTop');
              e.value = v;
              e.dispatchEvent(new Event('input', {bubbles: true}));
            }""", val)
            await asyncio.sleep(0.25)
            await page.click("#btnPickRun")
            await asyncio.sleep(0.9)
            got = posted("/api/picks/run")
            return got

        # --- 合法：35 ---
        got = await try_count("35", "35")
        body = None
        if got:
            try:
                body = json.loads(got[0]["body"])
            except Exception:
                body = None
        print("    填 35 -> 请求体:", body)
        ok("填 35 发出了请求", bool(got))
        ok("请求体里 top = 35", bool(body) and body.get("top") == 35,
           body.get("top") if body else None)

        # --- 合法：100 ---
        got = await try_count("100", "100")
        body = json.loads(got[0]["body"]) if got else None
        ok("填 100 也能用（上界内）", bool(body) and body.get("top") == 100)

        # --- 非法三种：必须拦下且不发请求 ---
        for bad in ("0", "999", "abc"):
            got = await try_count(bad, bad)
            ok("填 %r 被拦下（没发请求）" % bad, not got,
               ("居然发了：%s" % got[0]["body"][:80]) if got else "OK")
            # 顺便确认：给了提示 + 输入框描了红框
            tip = await page.evaluate("""() => {
              const t = document.querySelector('.toasts');
              return t ? t.innerText.trim().replace(/\\s+/g, ' ') : '';
            }""")
            bad_cls = await page.evaluate(
                "() => document.getElementById('pickTop').classList.contains('is-bad')")
            print("      填 %-5r 提示=%r 红框=%s" % (bad, tip[-46:], bad_cls))
            ok("填 %r 给了明确提示" % bad, ("抓多少个" in tip))
            ok("填 %r 输入框描了红框" % bad, bad_cls)

        # 改成合法的之后红框要消失
        await page.evaluate("""() => {
          const e = document.getElementById('pickTop');
          e.value = '20';
          e.dispatchEvent(new Event('input', {bubbles: true}));
        }""")
        await asyncio.sleep(0.3)
        still_bad = await page.evaluate(
            "() => document.getElementById('pickTop').classList.contains('is-bad')")
        ok("改成合法值后红框消失", not still_bad)

        # --- 留空 = 默认 ---
        reqs.clear()
        await page.evaluate("""() => {
          const e = document.getElementById('pickTop');
          e.value = '';
          e.dispatchEvent(new Event('input', {bubbles: true}));
        }""")
        await page.click("#btnPickRun")
        await asyncio.sleep(0.9)
        got = posted("/api/picks/run")
        body = json.loads(got[0]["body"]) if got else None
        ok("留空时走默认值 20", bool(body) and body.get("top") == 20,
           body.get("top") if body else None)

        # ==================================================================
        print()
        print("=" * 68)
        print("② 一键成片每组两个图片上传按钮")
        print("=" * 68)
        await page.click('[data-view="pipeline"]')
        await asyncio.sleep(1.5)

        # 造 2 组
        await page.evaluate("() => { while (window.PIPELINE.groups().length > 1) "
                            "window.PIPELINE.delGroup(0); }")
        await page.evaluate("() => window.PIPELINE.addGroup()")
        await asyncio.sleep(0.8)
        ng = await page.evaluate("() => window.PIPELINE.groups().length")
        ok("一键成片有 2 组", ng == 2, ng)

        # 控件渲染
        cnt = await page.evaluate("""() => {
          const f = document.querySelectorAll('.pipe-img-file[data-img-file="face"]').length;
          const g = document.querySelectorAll('.pipe-img-file[data-img-file="bg"]').length;
          const p = document.querySelectorAll('[data-img-pick="face"]').length;
          const q = document.querySelectorAll('[data-img-pick="bg"]').length;
          const first = document.querySelector('.pipe-group[data-gi="0"]');
          const imgField = first ? first.querySelector('.pipe-img-field') : null;
          const urlField = first ? first.querySelector('.pipe-url-field') : null;
          // 「在最上方」：img 块要排在 url 块前面
          let above = false;
          if (imgField && urlField) {
            above = !!(imgField.compareDocumentPosition(urlField)
                       & Node.DOCUMENT_POSITION_FOLLOWING);
          }
          return {face: f, bg: g, pickF: p, pickB: q, above};
        }""")
        print("    控件统计:", cnt)
        ok("每组都有脸图 file 框（2 个）", cnt["face"] == 2, cnt["face"])
        ok("每组都有背景图 file 框（2 个）", cnt["bg"] == 2, cnt["bg"])
        ok("每组都有「选择图片」按钮", cnt["pickF"] == 2 and cnt["pickB"] == 2)
        ok("图片区在商品链接的**上方**（用户要求）", cnt["above"])

        # 用真实接口上传（顺便验证 /api/upload 契约）
        reqs.clear()
        await page.set_input_files('.pipe-img-file[data-gi="0"][data-img-file="face"]',
                                   str(PNG_A))
        await asyncio.sleep(2.5)
        up = posted("/api/upload")
        print("    第 1 组传脸图 -> 发了 %d 个 /api/upload 请求" % len(up))
        if up:
            b0 = up[0]["body"]
            ok("上传走的是 FormData（多部分表单）",
               "form-data" in b0 and 'name="file"' in b0,
               b0[:90].replace("\r\n", "|"))
        ok("上传用 POST /api/upload", bool(up))

        st1 = await page.evaluate("""() => {
          const b = document.querySelector('.pipe-img-field[data-img-gi="0"]');
          const g = window.PIPELINE.groups()[0];
          return {status: b.querySelector('[data-img-status="face"]').textContent,
                  hasImg: !!b.querySelector('[data-img-thumb="face"] img'),
                  src: (b.querySelector('[data-img-thumb="face"] img') || {}).src || '',
                  path: g.face_image, name: g.face_name};
        }""")
        print("    第 1 组脸图:", st1)
        ok("上传后状态变成「已选：…」", "已选" in st1["status"])
        ok("缩略图显示出来了", st1["hasImg"], st1["src"][-40:])
        ok("存下了后端返回的路径", bool(st1["path"]), st1["path"])

        # 第 2 组传背景图
        reqs.clear()
        await page.set_input_files('.pipe-img-file[data-gi="1"][data-img-file="bg"]',
                                   str(PNG_B))
        await asyncio.sleep(2.5)
        st2 = await page.evaluate("""() => {
          const g = window.PIPELINE.groups();
          return {g0: {face: g[0].face_image, bg: g[0].bg_image},
                  g1: {face: g[1].face_image, bg: g[1].bg_image},
                  up2: true};
        }""")
        print("    两组各自的字段:", st2)
        ok("第 1 组只有 face_image（bg 还是空）",
           bool(st2["g0"]["face"]) and not st2["g0"]["bg"])
        ok("第 2 组只有 bg_image（face 还是空）",
           bool(st2["g1"]["bg"]) and not st2["g1"]["face"])
        ok("**两组没串**", st2["g0"]["face"] != st2["g1"]["bg"])

        # 提交：抓请求体
        await ctx.route("**/api/pipeline", lambda route: asyncio.ensure_future(
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True, "message": "已开始(测试)",
                                           "jobs": [{"id": "j1"}, {"id": "j2"}]}))))
        # 把两组都填成"能过校验"的样子
        await page.evaluate("""() => {
          const P = window.PIPELINE;
          P.setGroup(0, {url: 'https://x/1', publish: 'a', buyin: 'b', doubao: 'c'});
          P.setGroup(1, {url: 'https://x/2', publish: 'd', buyin: 'e', doubao: 'f'});
          // 账号下拉是动态刷的，直接把 state 里的 id 也塞进去
        }""")
        await asyncio.sleep(0.6)
        reqs.clear()
        # 直接调 collect()+validate() 看结构（提交按钮会走同一套）
        collected = await page.evaluate("() => window.PIPELINE.collect()")
        print("    collect() 的 task[0]:", json.dumps(
            {k: v for k, v in collected["tasks"][0].items()
             if k in ("url", "face_image", "bg_image")}, ensure_ascii=False))
        print("    collect() 的 task[1]:", json.dumps(
            {k: v for k, v in collected["tasks"][1].items()
             if k in ("url", "face_image", "bg_image")}, ensure_ascii=False))
        ok("task[0].face_image 有值",
           bool(collected["tasks"][0]["face_image"]))
        ok("task[0].bg_image 是空串（不是 undefined）",
           collected["tasks"][0]["bg_image"] == "")
        ok("task[1].bg_image 有值", bool(collected["tasks"][1]["bg_image"]))
        ok("task[1].face_image 是空串",
           collected["tasks"][1]["face_image"] == "")
        ok("两组的值不一样（没串）",
           collected["tasks"][0]["face_image"] != collected["tasks"][1]["bg_image"])

        # 真的点一次「开始发布」，拿真实请求体
        await page.evaluate("""() => {
          // 让账号下拉里真的有这几个 id，不然 validate 会拦
          const P = window.PIPELINE;
          P.data.accounts = {
            publish: [{id:'a',name:'号A'},{id:'d',name:'号D'}],
            buyin:   [{id:'b',name:'号B'},{id:'e',name:'号E'}],
            doubao:  [{id:'c',name:'号C'},{id:'f',name:'号F'}],
          };
          P.setGroup(0, {url:'https://x/1', publish:'a', buyin:'b', doubao:'c'});
          P.setGroup(1, {url:'https://x/2', publish:'d', buyin:'e', doubao:'f'});
        }""")
        await asyncio.sleep(0.8)
        v = await page.evaluate("() => window.PIPELINE.validate(window.PIPELINE.collect())")
        print("    validate() ->", repr(v))
        if not v:
            await page.click("#btnPipeGo")
            await asyncio.sleep(1.5)
            real = posted("/api/pipeline")
            if real:
                rb = json.loads(real[0]["body"])
                print("    ✅ 真实提交的请求体 tasks:")
                for i, t in enumerate(rb.get("tasks") or [], 1):
                    print("       第%d组 face_image=%r  bg_image=%r"
                          % (i, t.get("face_image"), t.get("bg_image")))
                ok("真实提交里 task[0].face_image 传出去了",
                   bool((rb.get("tasks") or [{}])[0].get("face_image")))
                ok("真实提交里两组不串",
                   (rb["tasks"][0].get("face_image") != rb["tasks"][1].get("bg_image")))
            else:
                ok("点「开始发布」发出了请求", False, "没抓到 /api/pipeline")
        else:
            ok("validate() 能通过（否则提交被拦）", False, v)

        # ---- ✕ 移除 ----
        await page.click('.pipe-img-field[data-img-gi="0"] [data-img-clear="face"]')
        await asyncio.sleep(0.8)
        after = await page.evaluate("""() => {
          const b = document.querySelector('.pipe-img-field[data-img-gi="0"]');
          const g = window.PIPELINE.groups()[0];
          return {path: g.face_image,
                  status: b.querySelector('[data-img-status="face"]').textContent,
                  hasImg: !!b.querySelector('[data-img-thumb="face"] img'),
                  xHidden: b.querySelector('[data-img-clear="face"]')
                            .classList.contains('hidden')};
        }""")
        print("    ✕ 之后:", after)
        ok("点 ✕ 后字段清空", after["path"] == "")
        ok("点 ✕ 后缩略图没了", not after["hasImg"])
        ok("点 ✕ 后状态回到「还没选」", "还没选" in after["status"])
        ok("点 ✕ 后 ✕ 自己藏起来", after["xHidden"])

        c2 = await page.evaluate("() => window.PIPELINE.collect()")
        ok("移除后提交里是空串", c2["tasks"][0]["face_image"] == "",
           repr(c2["tasks"][0]["face_image"]))

        # ---- 三主题截图 ----
        for th in ("dark", "light", "sepia"):
            await page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)",
                                th)
            await asyncio.sleep(0.5)
            await page.screenshot(path=str(OUT / ("pipe_imgs_%s.png" % th)))
            await page.click('[data-view="picks"]')
            await asyncio.sleep(0.6)
            await page.screenshot(path=str(OUT / ("picks_count_%s.png" % th)))
            await page.click('[data-view="pipeline"]')
            await asyncio.sleep(0.6)
        print("    截图写到:", OUT)

        print()
        print("    JS 报错:", errs or "无 ✅")
        ok("页面没有 JS 报错", not errs, errs[:3])

        await b.close()

    print()
    print("=" * 68)
    print("通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("   ✗", f)
    print("=" * 68)


asyncio.run(main())
