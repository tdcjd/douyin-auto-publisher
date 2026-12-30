# -*- coding: utf-8 -*-
"""
验证「选品历史批次可以删除」这件前端改动。

跑法（要先起服务）：
    .venv\\Scripts\\python.exe tools\\verify_picks_delete.py

测的东西：
  · 胶囊上有没有 ✕
  · 点 ✕ 会不会弹确认（拦掉 confirm 断言它被调用）
  · 确认后请求体对不对（{set: "..."}）
  · 取消确认 -> 不发请求
  · 删掉当前选中那批 -> 自动切到剩下的第一批
  · 删到一批不剩 -> 显示空状态
  · 点 ✕ 不会同时切换批次（stopPropagation 生效）
  · 后端返回失败时 error 被提示出来
"""
import asyncio
import json
import os
import pathlib
import sys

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

OUT = ROOT / "data" / "tmp" / "picks_del"
OUT.mkdir(parents=True, exist_ok=True)

PASS = []
FAIL = []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print("  %s %s%s" % ("[OK]  " if cond else "[FAIL]", name,
                         ("  " + str(extra)) if extra else ""))


def make_sets():
    """三条假批次（跟后端 list_sets 的结构一致）"""
    return [
        {"id": "童装_20261015_104348", "prompt": "童装", "count": 24, "source": "manual",
         "sort_by": "", "created_at": "2026-10-15 10:43:48", "account": "百应A"},
        {"id": "女童秋装_20261015_090000", "prompt": "女童秋装", "count": 20,
         "source": "manual", "sort_by": "sales", "created_at": "2026-10-15 09:00:00",
         "account": "百应A"},
        {"id": "连衣裙_20261014_200000", "prompt": "连衣裙", "count": 15,
         "source": "auto", "sort_by": "commission", "created_at": "2026-10-14 20:00:00",
         "account": "百应A"},
    ]


def set_detail(sid, sets):
    """某一批的详情（带 items）"""
    s = next((x for x in sets if x["id"] == sid), sets[0])
    d = dict(s)
    d["items"] = [{"title": "商品%d" % i, "price": 39.9 + i, "commission_rate": 20,
                   "sales_num": 100 * i, "image_url": "", "url": ""}
                  for i in range(1, min(s["count"], 4) + 1)]
    return d


async def scenario(pw, name, fn):
    """每个用例开一个**全新页面** —— 同一个页面反复 set_content 时
    Chromium 不会重跑 <script>，会让你误以为产品有 bug。"""
    print()
    print("=" * 68)
    print(name)
    print("=" * 68)
    b = await pw.chromium.launch(channel="chrome", headless=True)
    ctx = await b.new_context(viewport={"width": 1440, "height": 1000})
    page = await ctx.new_page()
    errs = []
    page.on("pageerror", lambda e: errs.append("PAGEERROR: " + str(e)))
    page.on("console",
            lambda m: errs.append("CONSOLE: " + m.text) if m.type == "error" else None)

    state = {"sets": make_sets(), "deletes": []}

    async def route_picks(route):
        await route.fulfill(status=200, content_type="application/json",
                            body=json.dumps({"ok": True, "sets": state["sets"],
                                             "set": set_detail(state["sets"][0]["id"],
                                                               state["sets"]),
                                             "accounts": [], "schedule": {}}))

    async def route_set(route):
        q = route.request.url.split("id=")[-1]
        from urllib.parse import unquote
        sid = unquote(q)
        await route.fulfill(status=200, content_type="application/json",
                            body=json.dumps({"ok": True,
                                             "set": set_detail(sid, state["sets"])}))

    async def route_delete(route):
        body = json.loads(route.request.post_data or "{}")
        sid = body.get("set") or ""
        state["deletes"].append(body)
        if state.get("fail_next"):
            await route.fulfill(status=400, content_type="application/json",
                                body=json.dumps({"ok": False,
                                                 "error": "这一批正在被抓取，暂时不能删",
                                                 "message": "这一批正在被抓取，暂时不能删",
                                                 "sets": state["sets"]}))
            return
        before = len(state["sets"])
        state["sets"] = [x for x in state["sets"] if x["id"] != sid]
        if len(state["sets"]) == before:
            await route.fulfill(status=400, content_type="application/json",
                                body=json.dumps({"ok": False, "error": "找不到这一批",
                                                 "message": "找不到这一批",
                                                 "sets": state["sets"]}))
            return
        await route.fulfill(status=200, content_type="application/json",
                            body=json.dumps({"ok": True,
                                             "message": "已删除这一批（%d 个商品）"
                                                        % (before - len(state["sets"])),
                                             "sets": state["sets"]}))

    await page.route("**/api/picks/delete", route_delete)
    await page.route("**/api/picks/set?**", route_set)
    await page.route("**/api/picks", route_picks)

    await page.goto("http://127.0.0.1:5000/", wait_until="domcontentloaded")
    await asyncio.sleep(3)
    await page.click('[data-view="picks"]')
    await asyncio.sleep(1.5)

    await fn(page, state, errs)
    await b.close()


async def main():
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        # ==============================================================
        async def t1(page, state, errs):
            """✕ 在不在 + 点它弹确认 + 请求体 + 取消不发请求"""
            n_tag = await page.locator("#pickSets .pick-set").count()
            n_x = await page.locator("#pickSets .pick-set-x").count()
            ok("三个批次胶囊都渲染出来了", n_tag == 3, "n=%d" % n_tag)
            ok("每个胶囊上都有 ✕", n_x == 3, "n=%d" % n_x)

            # 装一个假的 confirm，记录它被调了什么、返回什么
            await page.evaluate("""() => {
              window.__confirmCalls = [];
              window.__confirmAnswer = false;
              window.confirm = (msg) => {
                window.__confirmCalls.push(msg);
                return window.__confirmAnswer;
              };
            }""")

            # ---- 先测"取消" -> 不该发请求 ----
            await page.locator("#pickSets .pick-set").nth(0).locator(".pick-set-x").click()
            await asyncio.sleep(0.6)
            calls = await page.evaluate("() => window.__confirmCalls")
            ok("点 ✕ 弹出了确认框", len(calls) == 1, "calls=%d" % len(calls))
            if calls:
                msg = calls[0]
                ok("确认文案里说了是哪一批", "童装" in msg, repr(msg[:60]))
                ok("确认文案里说了有多少个商品", "24" in msg, repr(msg[:60]))
                ok("确认文案里说了不能恢复", "不能恢复" in msg)
            ok("选「取消」时不发删除请求", len(state["deletes"]) == 0,
               state["deletes"])

            # ---- 再测"确认" -> 发请求，且请求体对 ----
            await page.evaluate("() => { window.__confirmAnswer = true; }")
            await page.locator("#pickSets .pick-set").nth(0).locator(".pick-set-x").click()
            await asyncio.sleep(1.2)
            ok("选「确定」后发出了删除请求", len(state["deletes"]) == 1,
               state["deletes"])
            if state["deletes"]:
                body = state["deletes"][0]
                ok("请求体是 {set: '<那一批的id>'}",
                   body.get("set") == "童装_20261015_104348", body)
            left = await page.locator("#pickSets .pick-set").count()
            ok("删完列表刷新成 2 个批次", left == 2, "n=%d" % left)
            toast = await page.locator(".toasts").inner_text()
            ok("弹了 toast 提示（用的是后端 message）", "已删除" in toast, repr(toast[:60]))

        await scenario(pw, "① ✕ / 确认框 / 请求体 / 取消不发请求", t1)

        # ==============================================================
        async def t2(page, state, errs):
            """点 ✕ 不该同时切换批次（stopPropagation）"""
            await page.evaluate("""() => {
              window.confirm = () => false;   // 一律取消，这样不会真的删掉
            }""")
            # 当前选中的是第 1 批；去点第 3 批的 ✕
            cur_before = await page.evaluate(
                "() => { const b = document.querySelector('#pickSets .pick-set.on');"
                " return b ? b.textContent : ''; }")
            await page.locator("#pickSets .pick-set").nth(2).locator(".pick-set-x").click()
            await asyncio.sleep(0.8)
            cur_after = await page.evaluate(
                "() => { const b = document.querySelector('#pickSets .pick-set.on');"
                " return b ? b.textContent : ''; }")
            ok("点第 3 批的 ✕ 不会把当前批次切过去",
               cur_before.strip() == cur_after.strip(),
               repr(cur_before[:28]) + " -> " + repr(cur_after[:28]))
            toast = await page.locator(".toasts").inner_text()
            ok("取消时也没有误报删除成功", "已删除" not in toast, repr(toast[:50]))

        await scenario(pw, "② 点 ✕ 不切换批次（stopPropagation）", t2)

        # ==============================================================
        async def t3(page, state, errs):
            """删掉「当前正在看」的那批 -> 自动切到剩下的第一批"""
            await page.evaluate("""() => {
              window.confirm = () => true;
            }""")
            # 先点第 2 批，让它成为当前选中
            await page.locator("#pickSets .pick-set").nth(1).click()
            await asyncio.sleep(1.0)
            cur = await page.evaluate(
                "() => { const b = document.querySelector('#pickSets .pick-set.on');"
                " return b ? b.textContent : ''; }")
            ok("已切到第 2 批（女童秋装）", "女童秋装" in cur, repr(cur[:30]))

            # 删掉它
            await page.locator("#pickSets .pick-set").nth(1).locator(".pick-set-x").click()
            await asyncio.sleep(1.5)

            left = await page.locator("#pickSets .pick-set").count()
            ok("删完剩 2 个批次", left == 2, "n=%d" % left)
            now = await page.evaluate(
                "() => { const b = document.querySelector('#pickSets .pick-set.on');"
                " return b ? b.textContent : ''; }")
            ok("自动切到了剩下的第一批（童装）", "童装" in now, repr(now[:30]))
            meta = await page.locator("#pickMeta").inner_text()
            ok("结果区跟着换了（右上角 meta 有内容）", bool(meta.strip()), repr(meta[:50]))
            grid = await page.locator("#pickGrid .pick-card").count()
            ok("网格里真的画出了商品", grid > 0, "n=%d" % grid)

        await scenario(pw, "③ 删当前批次 -> 自动切第一批", t3)

        # ==============================================================
        async def t4(page, state, errs):
            """全删光 -> 显示空状态"""
            await page.evaluate("""() => { window.confirm = () => true; }""")
            for _ in range(3):
                n = await page.locator("#pickSets .pick-set").count()
                if n == 0:
                    break
                await page.locator("#pickSets .pick-set").nth(0).locator(".pick-set-x").click()
                await asyncio.sleep(1.2)

            n = await page.locator("#pickSets .pick-set").count()
            ok("三批全删光", n == 0, "n=%d" % n)
            sets_box_hidden = await page.evaluate(
                "() => getComputedStyle(document.getElementById('pickSets')).display")
            ok("批次区收起来了（没留空白）", sets_box_hidden == "none", sets_box_hidden)

            empty_vis = await page.is_visible("#pickEmpty")
            ok("空状态露出来了", empty_vis)
            empty_txt = await page.locator("#pickEmpty").inner_text()
            ok("空状态文案是有用的", "抓取热销商品" in empty_txt, repr(empty_txt[:60]))
            grid = await page.locator("#pickGrid .pick-card").count()
            ok("网格里没有残留商品", grid == 0, "n=%d" % grid)

        await scenario(pw, "④ 全删光 -> 空状态", t4)

        # ==============================================================
        async def t5(page, state, errs):
            """后端拒绝时要把 error 原样提示出来"""
            state["fail_next"] = True
            await page.evaluate("""() => {
              window.confirm = () => true;
              window.__toasts = [];
            }""")
            await page.evaluate("""() => {
              // 直接调产品自己的删除逻辑，绕开 confirm
              window.PICKS.data.sets = window.PICKS.data.sets;
            }""")
            await page.locator("#pickSets .pick-set").nth(0).locator(".pick-set-x").click()
            await asyncio.sleep(1.2)
            toast = await page.locator(".toasts").inner_text()
            ok("把后端的 error 原样提示出来了", "正在被抓取" in toast, repr(toast[:80]))
            ok("失败时没说「已删除」", "已删除" not in toast, repr(toast[:60]))
            left = await page.locator("#pickSets .pick-set").count()
            ok("失败时列表没被改动", left == 3, "n=%d" % left)

        await scenario(pw, "⑤ 后端拒绝 -> error 原样提示", t5)

        # ==============================================================
        async def t6(page, state, errs):
            """三主题截图"""
            await page.evaluate("""() => { window.confirm = () => false; }""")
            for theme in ("dark", "light", "sepia"):
                await page.evaluate(
                    "(t) => { document.documentElement.setAttribute('data-theme', t); }",
                    theme)
                await asyncio.sleep(0.8)
                await page.locator("#pickSets").screenshot(
                    path=str(OUT / ("sets_%s.png" % theme)))
                await page.screenshot(path=str(OUT / ("full_%s.png" % theme)))
            ok("三主题截图都出了",
               all((OUT / ("sets_%s.png" % t)).is_file()
                   for t in ("dark", "light", "sepia")))

        await scenario(pw, "⑥ 三主题截图", t6)

    print()
    print("=" * 68)
    print("通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print("  -", f)
    print("=" * 68)
    print("截图在", OUT)


asyncio.run(main())
