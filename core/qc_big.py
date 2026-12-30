# -*- coding: utf-8 -*-
"""
大千川号专用逻辑（新功能，2026-10-27）。

大千川号 = 可以**给小千川号发布的作品**投放的千川号。
它和小千川号的区别只在两个地方：

  ① 「添加小千川号」
     千川首页 → 右上角头像/昵称 → 账户管理 → 抖音号授权 →
     蓝色「+ 添加抖音号」→ 填**抖音号ID + 达人合作码** →
     授权类型勾「合作达人」→ 授权时间勾「7 天」→ 勾选协议 → 确定

  ② 「投放时选抖音号」
     商品全域投放页点「选择抖音号」→ 在搜索框里输入**小千川号昵称** →
     点选那一个 → 后面流程与小千川号完全一致

本模块只负责这两件事 + 本地记录（哪个大千川号挂了哪些小千川号）。
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import config
from core import store

LINKS_FILE = config.DATA_DIR / "qc_big_links.json"


# ---------------------------------------------------------------------------
# 本地记录：大千川号 → 挂的小千川号
# ---------------------------------------------------------------------------
def _load() -> Dict[str, Any]:
    try:
        if LINKS_FILE.is_file():
            doc = json.loads(LINKS_FILE.read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                return doc
    except Exception:
        pass
    return {}


def _save(doc: Dict[str, Any]) -> None:
    try:
        LINKS_FILE.parent.mkdir(parents=True, exist_ok=True)
        LINKS_FILE.write_text(json.dumps(doc, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    except Exception:
        pass


def list_small_of(big_id: str) -> List[Dict[str, Any]]:
    """某大千川号下挂的所有小千川号（按添加顺序，也就是投放顺序）。"""
    doc = _load()
    lst = doc.get(big_id) or []
    return lst if isinstance(lst, list) else []


def add_small_record(big_id: str, item: Dict[str, Any]) -> bool:
    doc = _load()
    lst = doc.get(big_id) or []
    if not isinstance(lst, list):
        lst = []
    nick = str(item.get("nickname") or "").strip()
    did = str(item.get("douyin_id") or "").strip()
    for x in lst:
        if (nick and x.get("nickname") == nick) or (did and x.get("douyin_id") == did):
            return False
    lst.append(item)
    doc[big_id] = lst[: int(getattr(config, "QC_BIG_MAX_SMALL", 30) or 30)]
    _save(doc)
    return True


def remove_small_record(big_id: str, nickname: str = "",
                        douyin_id: str = "") -> bool:
    doc = _load()
    lst = doc.get(big_id) or []
    if not isinstance(lst, list):
        return False
    keep = [x for x in lst
            if not ((nickname and x.get("nickname") == nickname)
                    or (douyin_id and x.get("douyin_id") == douyin_id))]
    if len(keep) == len(lst):
        return False
    doc[big_id] = keep
    _save(doc)
    return True


def set_order(big_id: str, names: List[str]) -> bool:
    """按前端给的昵称顺序重排（投放顺序）。"""
    doc = _load()
    lst = doc.get(big_id) or []
    if not isinstance(lst, list) or not lst:
        return False
    by = {str(x.get("nickname") or ""): x for x in lst}
    new = [by[n] for n in names if n in by]
    for x in lst:
        if x not in new:
            new.append(x)
    doc[big_id] = new
    _save(doc)
    return True


# ---------------------------------------------------------------------------
# 页面动作
# ---------------------------------------------------------------------------
async def _click_text(page, text: str, timeout: int = 6000,
                      log=None) -> bool:
    """按文字点（先精确，再包含）。"""
    try:
        loc = page.get_by_text(text, exact=True)
        if await loc.count():
            it = loc.first
            await it.scroll_into_view_if_needed(timeout=3000)
            await it.click(timeout=timeout)
            return True
    except Exception:
        pass
    try:
        loc = page.get_by_text(text, exact=False)
        n = await loc.count()
        for k in range(min(n, 5)):
            it = loc.nth(k)
            try:
                if not await it.is_visible():
                    continue
                await it.scroll_into_view_if_needed(timeout=2500)
                await it.click(timeout=timeout)
                return True
            except Exception:
                continue
    except Exception:
        pass
    if log:
        log("  ⚠ 没点到「%s」" % text)
    return False


async def open_account_page(ctx, page, log) -> bool:
    """
    千川首页 → 右上角**头像 + 昵称** → 账户管理页。

    用户截图：右上角显示「勇」+「勇科百货1」+ ID，点它进账户信息页。
    """
    try:
        await page.goto(config.QC_HOME, wait_until="domcontentloaded", timeout=60000)
        await asyncio.sleep(4)
    except Exception as exc:
        log("  打开千川首页失败：%s" % str(exc)[:60])
        return False
    # 找右上角「头像 + 昵称」那一块：文字里带 ID: 且位于页面右上
    try:
        info = await page.evaluate(
            """() => {
              const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
              const cands = [...document.querySelectorAll('div,span,a')]
                .filter((el) => {
                  const r = el.getBoundingClientRect();
                  if (r.width < 40 || r.height < 20) return false;
                  if (getComputedStyle(el).display === 'none') return false;
                  // 右上角区域
                  if (r.top > 90 || r.left < window.innerWidth * 0.62) return false;
                  const t = norm(el.innerText);
                  return t.indexOf('ID') >= 0 && t.length < 60;
                });
              if (!cands.length) return null;
              cands.sort((a, b) => {
                const ra = a.getBoundingClientRect();
                const rb = b.getBoundingClientRect();
                return (ra.width * ra.height) - (rb.width * rb.height);
              });
              const r = cands[0].getBoundingClientRect();
              return {x: Math.round(r.left + r.width / 2),
                      y: Math.round(r.top + r.height / 2),
                      text: norm(cands[0].innerText).slice(0, 30)};
            }""")
    except Exception:
        info = None
    if not info:
        log("  ⚠ 没找到右上角的头像/昵称")
        return False
    try:
        await page.mouse.click(info["x"], info["y"])
        log("  点了右上角账号区（%s）" % (info.get("text") or "")[:18])
        await asyncio.sleep(3)
        return True
    except Exception as exc:
        log("  点账号区失败：%s" % str(exc)[:50])
        return False


async def _page_text(page) -> str:
    try:
        return str(await page.evaluate(
            """() => (document.body ? document.body.innerText : '')""") or "")
    except Exception:
        return ""


async def _click_by_text(page, text: str, left_max: int = 0) -> bool:
    """点页面上"文字正好是 text"的最小元素（可选：只点左边的，用于左侧菜单）。"""
    try:
        pos = await page.evaluate(
            """([txt, lm]) => {
              const norm = (s) => (s || '').replace(/\\s+/g, '');
              let best = null;
              document.querySelectorAll('div,li,a,span,button').forEach((el) => {
                const r = el.getBoundingClientRect();
                if (r.width < 12 || r.height < 10) return;
                if (lm && r.left > lm) return;
                if (norm(el.innerText) !== txt) return;
                const area = r.width * r.height;
                if (!best || area < best.area) {
                  best = {x: Math.round(r.left + r.width / 2),
                          y: Math.round(r.top + r.height / 2), area: area};
                }
              });
              return best;
            }""", [text.replace(" ", ""), int(left_max)])
        if pos:
            await page.mouse.click(int(pos["x"]), int(pos["y"]))
            return True
    except Exception:
        pass
    try:
        loc = page.get_by_text(text, exact=True)
        if await loc.count():
            await loc.first.click(timeout=4000)
            return True
    except Exception:
        pass
    return False


async def goto_douyin_auth(page, log, cancel=None) -> bool:
    """
    进入「抖音号授权」页（用户 2026-11-01 明确）：

      ① 点右上角头像（带 ID 的账号区）→ 进「账户管理」页
      ② 在账户管理页**左侧菜单**点「抖音号授权」
      ③ 等右边内容出现「添加抖音号」按钮 → 到位

    返回 True 表示到位了。
    """
    import asyncio as _a

    async def _has_add_btn() -> bool:
        return "添加抖音号" in (await _page_text(page))

    # ⓪ 不在千川页面就先回首页
    try:
        _u = str(page.url or "")
        if (not _u) or _u == "about:blank" or "qianchuan" not in _u:
            log("  当前不是千川页面（%s），先回首页" % (_u[:40] or "about:blank"))
            await page.goto(config.QC_HOME, wait_until="domcontentloaded",
                            timeout=60000)
            await _a.sleep(4.5)
    except Exception as exc:
        log("  ⚠ 回千川首页失败：%s" % str(exc)[:50])

    if await _has_add_btn():
        log("  页面已经在「抖音号授权」（能看到「添加抖音号」）")
        return True

    # ① 点右上角账号区（带 ID: 数字 的那块）
    clicked = False
    for _try in range(1, 4):
        try:
            box = await page.evaluate(
                """() => {
                  const W = window.innerWidth;
                  let best = null;
                  document.querySelectorAll('div,span,a,button').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.top > 120 || r.left < W * 0.45) return;
                    if (r.width < 40 || r.height < 14 || r.width > 460) return;
                    const t = (el.innerText || '').replace(/\\s+/g, ' ');
                    if (!/ID[:：]?\\s*\\d{6,}/.test(t)) return;
                    if (!best || r.width < best.w) {
                      best = {x: Math.round(r.left + Math.min(26, r.width / 4)),
                              y: Math.round(r.top + r.height / 2), w: r.width};
                    }
                  });
                  return best;
                }""" )
        except Exception:
            box = None

        if box:
            log("  账号区位置：x=%d y=%d（第 %d 次）"
                % (int(box["x"]), int(box["y"]), _try))
            try:
                await page.mouse.move(int(box["x"]), int(box["y"]))
                await _a.sleep(0.4)
                await page.mouse.click(int(box["x"]), int(box["y"]))
                clicked = True
            except Exception:
                pass
        else:
            vp = page.viewport_size or {"width": 1440, "height": 900}
            W = int(vp["width"])
            for (dx, dy) in ((60, 24), (120, 40), (200, 60)):
                log("  没读到账号区，按坐标点右上角 (W-%d, %d)" % (dx, dy))
                try:
                    await page.mouse.click(W - dx, dy)
                    await _a.sleep(1.0)
                except Exception:
                    continue
                if "账户" in (await _page_text(page)):
                    break

        await _a.sleep(2.0)

        # 菜单里如果有「账户管理 / 账户信息」，点进去
        txt = await _page_text(page)
        for label in ("账户管理", "账户信息"):
            if label in txt:
                if await _click_by_text(page, label):
                    log("  已点菜单「%s」" % label)
                    await _a.sleep(3.0)
                break

        if await _has_add_btn():
            break
        # 已经在账户管理页（左侧有抖音号授权）也算成功一半
        if "抖音号授权" in (await _page_text(page)):
            break
        await _a.sleep(1.0)

    # ② 左侧菜单：**先点「账户管理」展开列表**，再点「抖音号授权」
    #    （用户 2026-11-01：点头像进账户页后，左边列表是收起的，要先展开）
    for _try in range(1, 5):
        if await _has_add_btn():
            break

        txt = await _page_text(page)

        # 2.1 展开左侧列表：「账户管理」（收起的菜单点一下会展开）
        try:
            expanded = await _click_by_text(page, "账户管理", left_max=360)
            if expanded:
                log("  已点左侧「账户管理」展开列表（第 %d 次）" % _try)
                await _a.sleep(1.8)
            else:
                # 有些版本文案是「账户」/「账户信息」
                for _lab in ("账户", "账户信息"):
                    if await _click_by_text(page, _lab, left_max=360):
                        log("  已点左侧「%s」展开列表" % _lab)
                        await _a.sleep(1.8)
                        break
        except Exception as exc:
            log("  ⚠ 展开左侧列表出错：%s" % str(exc)[:50])

        txt = await _page_text(page)
        if "抖音号授权" not in txt:
            log("  （第 %d 次：展开后还是没看到「抖音号授权」）" % _try)
            await _a.sleep(1.5)
            continue

        # 2.2 点「抖音号授权」（只点左边的菜单项）
        try:
            clicked2 = await _click_by_text(page, "抖音号授权", left_max=360)
            if not clicked2:
                clicked2 = await _click_by_text(page, "抖音号授权")
            log("  %s 点左侧「抖音号授权」（第 %d 次）"
                % ("已" if clicked2 else "⚠ 没", _try))
        except Exception as exc:
            log("  ⚠ 点「抖音号授权」出错：%s" % str(exc)[:50])

        # 2.3 等内容出来（最多 12 秒）
        for _w in range(8):
            await _a.sleep(1.5)
            if await _has_add_btn():
                break
        if await _has_add_btn():
            break

    ok = await _has_add_btn()
    if ok:
        log("  已进入「抖音号授权」页（有「添加抖音号」）")
    else:
        try:
            log("  ⚠ 没进入「抖音号授权」页，当前：%s" % str(page.url)[:80])
        except Exception:
            pass
    return ok


async def _fill_auth_dialog(page, douyin_id: str, coop_code: str, log,
                             months_days: str = "180天") -> Dict[str, Any]:
    """
    在「添加抖音号」弹窗里按真实结构填：抖音号 / 合作码 / 合作达人 / 180天 / 协议 / 确 定。
    （结构来自用户录制：aurora-qc 组件）
    """
    import asyncio as _a

    async def _say(msg: str) -> None:
        """log 可能是 async（job.log）也可能是普通函数，两种都安全。"""
        try:
            _r = log(msg)
            if hasattr(_r, "__await__"):
                await _r
        except Exception:
            pass

    res = {"filled": False, "type": False, "time": False,
           "agree": False, "submit": False}

    # ① 两个输入框（按 placeholder）
    try:
        r = await page.evaluate(
            """([did, code]) => {
              const norm = (s) => (s || '').replace(/\\s+/g, '');
              const ins = [...document.querySelectorAll('input,textarea')];
              const byPh = (kw) => ins.find((el) => norm(el.placeholder || '').indexOf(kw) >= 0);
              const a = byPh('认证的抖音号') || byPh('抖音号');
              const b = byPh('合作码');
              const setV = (el, v) => {
                if (!el) return false;
                el.focus(); el.click();
                const setter = Object.getOwnPropertyDescriptor(
                  window.HTMLInputElement.prototype, 'value').set;
                setter.call(el, String(v));
                el.dispatchEvent(new Event('input', {bubbles: true}));
                el.dispatchEvent(new Event('change', {bubbles: true}));
                el.blur();
                return String(el.value) === String(v);
              };
              return {a: setV(a, did), b: setV(b, code), n: ins.length};
            }""", [douyin_id, coop_code])
        res["filled"] = bool((r or {}).get("a") and (r or {}).get("b"))
        log("  填写抖音号/合作码：%s（%s 个输入框）"
            % ("成功" if res["filled"] else "可能没填上", (r or {}).get("n")))
    except Exception as exc:
        log("  ⚠ 填写输入框出错：%s" % str(exc)[:60])
    await _a.sleep(0.8)

    # ② 单选组：授权类型「合作达人」、授权时间「180天」
    async def _radio_groups():
        """返回页面上所有单选组（按出现顺序）。"""
        locs = []
        for sel in ("div.aurora-qc-radio-group",
                    "div.oc-radio-group",
                    "div[class*=radio-group]"):
            try:
                loc = page.locator(sel)
                n = await loc.count()
            except Exception:
                n = 0
            if n:
                for k in range(n):
                    locs.append((sel, loc.nth(k)))
                break
        return locs

    async def _radio_state(label_text: str, group_index: int = 0) -> str:
        """看这一组里目标选项是不是选中状态。"""
        groups = await _radio_groups()
        if group_index >= len(groups):
            return "nogroup"
        sel, grp = groups[group_index]
        try:
            opts = grp.locator("label, div.aurora-qc-radio-wrapper")
            n = await opts.count()
        except Exception:
            return "nogroup"
        lab = label_text.replace(" ", "")
        for k in range(n):
            el = opts.nth(k)
            try:
                t = await el.inner_text() or ""
            except Exception:
                continue
            first = ""
            for ln in t.split("\n"):
                if ln.replace(" ", "").strip():
                    first = ln.replace(" ", "").strip()
                    break
            if first != lab:
                continue
            try:
                cls = (await el.get_attribute("class")) or ""
                if "checked" in cls and "unchecked" not in cls:
                    return "checked"
                inp = el.locator("input")
                if await inp.count():
                    if await inp.first.is_checked():
                        return "checked"
            except Exception:
                pass
            return "unchecked"
        return "notfound"

    async def _pick_radio(label_text: str, exclude: str = "",
                          group_index: int = 0, option_index: int = -1) -> bool:
        """
        勾选某一组里的某个单选（授权类型=组0，授权时间=组1）。
        先按文字找，找不到再用 option_index 兜底。
        """
        lab = label_text.replace(" ", "")
        ex = exclude.replace(" ", "")

        st = await _radio_state(label_text, group_index)
        if st == "checked":
            await _say("  「%s」已经是选中状态" % label_text)
            return True

        for _try in range(1, 4):
            groups = await _radio_groups()
            if not groups:
                await _say("  ⚠ 页面上没找到单选组（aurora-qc-radio-group）")
                return False
            if group_index >= len(groups):
                await _say("  ⚠ 只有 %d 个单选组，找不到第 %d 组"
                           % (len(groups), group_index + 1))
                return False

            sel, grp = groups[group_index]
            try:
                opts = grp.locator("label, div.aurora-qc-radio-wrapper")
                n = await opts.count()
            except Exception:
                n = 0
            if not n:
                try:
                    opts = grp.locator("label, div.aurora-qc-radio-wrapper, span.aurora-qc-radio")
                    n = await opts.count()
                except Exception:
                    n = 0

            texts, target = [], None
            for k in range(n):
                el = opts.nth(k)
                try:
                    t = await el.inner_text() or ""
                except Exception:
                    t = ""
                first = ""
                for ln in t.split("\n"):
                    if ln.replace(" ", "").strip():
                        first = ln.replace(" ", "").strip()
                        break
                texts.append(first)
                if target is None and first == lab and (not ex or ex not in first):
                    target = el
            if target is None and 0 <= option_index < n:
                target = opts.nth(option_index)
                await _say("  按文字没匹配到，改点该组第 %d 个选项（文字：%s）"
                           % (option_index + 1, texts))

            if target is None:
                await _say("  ⚠ 组 %d 里没有目标选项（该组文字：%s）"
                           % (group_index + 1, texts))
                await _a.sleep(1.0)
                continue

            try:
                await target.scroll_into_view_if_needed(timeout=3000)
            except Exception:
                pass
            try:
                await target.click(timeout=5000, force=True)
            except Exception:
                try:
                    inp2 = target.locator("input")
                    if await inp2.count():
                        await inp2.first.click(timeout=4000, force=True)
                    else:
                        await target.evaluate("el => el.click()")
                except Exception:
                    try:
                        await target.evaluate("el => el.click()")
                    except Exception:
                        pass
            await _a.sleep(1.2)

            st = await _radio_state(label_text, group_index)
            if st == "checked":
                await _say("  ✅ 已勾选：%s（组 %d）" % (label_text, group_index + 1))
                return True
            await _say("  （第 %d 次点「%s」后状态：%s）" % (_try, label_text, st))
            await _a.sleep(0.8)

        await _say("  ⚠ 没勾上：%s（当前 %s）"
                   % (label_text, await _radio_state(label_text, group_index)))
        return False

    # 授权类型：合作达人（第一组里精确匹配，排除「合作达人·直播」）
    res["type"] = await _pick_radio("合作达人", group_index=0, option_index=1)
    if not res["type"]:
        # 再试一次：授权类型组的第 2 个选项就是「合作达人」
        await _say("  再试一次：点授权类型组的第 2 个选项")
        res["type"] = await _pick_radio("合作达人", group_index=0, option_index=1)
    # 授权时间：180天（第二组）
    res["time"] = await _pick_radio(months_days, exclude="自定义",
                                    group_index=1, option_index=3)

    # ③ 协议复选框（弹窗底部 label.aurora-qc-checkbox-wrapper）
    try:
        r = await page.evaluate(
            """() => {
              const boxes = [...document.querySelectorAll(
                'div.aurora-qc-modal-footer label.aurora-qc-checkbox-wrapper, label.aurora-qc-checkbox-wrapper')];
              if (!boxes.length) return false;
              const el = boxes[boxes.length - 1];
              const r = el.getBoundingClientRect();
              if (r.width < 8) return false;
              el.click();
              return true;
            }""" )
        if r:
            res["agree"] = True
            log("  已勾选协议复选框")
        else:
            log("  ⚠ 没找到协议复选框")
    except Exception:
        log("  ⚠ 勾协议出错")
    await _a.sleep(0.6)

    # ③.5 提交前检查：页面还红字「请选择授权类型」就再勾（最多 3 轮）
    for _rt in range(1, 4):
        try:
            _txt = await page.evaluate(
                """() => (document.body ? document.body.innerText : '')""") or ''
            if '请选择授权类型' not in _txt:
                break
            log("  ⚠ 页面提示「请选择授权类型」—— 第 %d 次补勾合作达人" % _rt)
            res["type"] = await _pick_radio("合作达人")
            await _a.sleep(1.0)
        except Exception:
            break

    # ④ 点「确 定」（真实文字中间有空格，必须归一化后比较）
    for _try in range(1, 4):
        try:
            hit = await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '');
                  let best = null;
                  document.querySelectorAll('button').forEach((b) => {
                    const r = b.getBoundingClientRect();
                    if (r.width < 20 || r.height < 16) return;
                    const t = norm(b.innerText);
                    if (t !== '确定' && t !== '确认') return;
                    best = {x: Math.round(r.left + r.width / 2),
                            y: Math.round(r.top + r.height / 2)};
                  });
                  return best;
                }""" )
            if hit:
                await page.mouse.click(int(hit["x"]), int(hit["y"]))
                res["submit"] = True
                log("  已点「确 定」")
                break
        except Exception:
            pass
        try:
            loc = page.locator("button.aurora-qc-btn:has-text('确')")
            if await loc.count():
                await loc.last.click(timeout=4000)
                res["submit"] = True
                log("  已点「确定」（按钮兜底）")
                break
        except Exception:
            pass
        await _a.sleep(1.2)
    if not res["submit"]:
        log("  ⚠ 没点到「确 定」")
    # ★ 用户要求（2026-11-03）：点完「确定」后**等 10 秒**，让后台把授权提交完再关页面
    log("  已提交，等 10 秒再关窗口…")
    await _a.sleep(10)
    return res


async def add_small(bm, big_account_id: str, douyin_id: str, coop_code: str,
                    log, cancel=None) -> Dict[str, Any]:
    """
    给大千川号添加一个小千川号（抖音号授权）。

    返回 {"ok": bool, "nickname": "", "message": ""}
    """
    out = {"ok": False, "nickname": "", "message": ""}
    ctx = page = None
    try:
        ctx, page = await bm.open_context(big_account_id)

        # ★★ 关键修复（2026-11-01）：先把千川首页打开！
        #   以前直接去找头像菜单，页面还停在 about:blank，
        #   所以永远"没读到头像 / 没看到投放授权"。
        try:
            await page.goto(config.QC_HOME, wait_until="domcontentloaded",
                            timeout=60000)
            await asyncio.sleep(4.5)
            log("  已打开千川首页：%s" % str(page.url)[:70])
        except Exception as exc:
            log("  ⚠ 打开千川首页失败：%s" % str(exc)[:60])

        # 没登录就先等用户扫码（最多 90 秒）
        try:
            _txt = await page.evaluate(
                """() => (document.body ? document.body.innerText : '')""") or ""
            if ("扫码" in _txt and "登录" in _txt) or "登录/注册" in _txt:
                log("  ⚠ 千川还没登录 —— 请在打开的窗口里扫码（最多等 90 秒）")
                for _i in range(30):
                    await asyncio.sleep(3)
                    _t2 = await page.evaluate(
                        """() => (document.body ? document.body.innerText : '')""") or ""
                    if not (("扫码" in _t2) or ("登录/注册" in _t2)):
                        log("  ✅ 已登录")
                        break
        except Exception:
            pass

        # ★ 用户指定路径：头像 → 投放授权 → 左侧「抖音号授权」
        _arrived = False
        try:
            _arrived = await goto_douyin_auth(page, log, cancel)
        except Exception as exc:
            log("  ⚠ 走「投放授权」入口失败：%s" % str(exc)[:60])
        if not _arrived:
            # 兜底：老路径（账户管理页）
            log("  改走「账户管理」入口…")
            if not await open_account_page(ctx, page, log):
                out["message"] = "没进入账户管理页"
                return out
            if not await _click_text(page, "抖音号授权", log=log):
                out["message"] = "没找到「抖音号授权」"
                return out
            await asyncio.sleep(3)
        # 蓝色「+ 添加抖音号」——按钮文字可能是「添加抖音号」
        ok_btn = await _click_text(page, "添加抖音号", log=log)
        if not ok_btn:
            try:
                await page.get_by_role("button", name="添加抖音号").first.click(
                    timeout=5000)
                ok_btn = True
            except Exception:
                ok_btn = False
        if not ok_btn:
            out["message"] = "没找到「添加抖音号」按钮"
            return out
        await asyncio.sleep(2.5)

        # ② 按录制到的真实结构填弹窗（aurora-qc 组件）
        _res = await _fill_auth_dialog(page, douyin_id, coop_code, log)
        done = bool(_res.get("submit"))
        log("  弹窗操作结果：填号=%s 合作达人=%s 180天=%s 协议=%s 确定=%s"
            % (_res.get("filled"), _res.get("type"), _res.get("time"),
               _res.get("agree"), _res.get("submit")))
        await asyncio.sleep(3)

        # ③ 校验：列表里出现这个抖音号（授权生效）
        nick = ""
        try:
            rows = await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                  const out = [];
                  document.querySelectorAll('div,li,tr').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 120 || r.height < 30) return;
                    const t = norm(el.innerText);
                    if (t.indexOf('授权生效') >= 0 && t.length < 120) out.push(t);
                  });
                  return out.slice(0, 10);
                }""" )
        except Exception:
            rows = []
        for t in (rows or []):
            if douyin_id and douyin_id in t:
                parts = t.split("ID:")
                nick = (parts[0] or "").strip()[:24]
                break

        out["ok"] = bool(done)
        out["nickname"] = nick or douyin_id
        out["message"] = ("已添加：%s" % (nick or douyin_id)) if done else "点确定没成功"
        log("  %s" % out["message"])
        return out
    except Exception as exc:
        log("  添加小千川号出错：%s" % str(exc)[:80])
        out["message"] = str(exc)[:80]
        return out
    finally:
        try:
            await bm.close_context(big_account_id, force=True)
        except Exception:
            pass


async def scrape_small_list(page) -> List[Dict[str, Any]]:
    """从「抖音号授权」页把已授权的小千川号抓下来（昵称/ID/头像）。"""
    try:
        rows = await page.evaluate(
            """() => {
              const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
              const vis = (el) => {
                const r = el.getBoundingClientRect();
                return r.width > 300 && r.height > 40;
              };
              const out = [];
              document.querySelectorAll('tr,div').forEach((el) => {
                if (!vis(el)) return;
                const t = norm(el.innerText);
                if (t.indexOf('授权生效') < 0 && t.indexOf('待处理') < 0) return;
                if (t.length > 160) return;
                const img = el.querySelector('img');
                out.push({text: t,
                          avatar: img ? (img.src || '') : ''});
              });
              return out.slice(0, 40);
            }""")
    except Exception:
        return []
    res = []
    for r in (rows or []):
        t = str(r.get("text") or "")
        did = ""
        if "ID:" in t:
            did = t.split("ID:")[1].split()[0].strip()
        nick = t.split("ID:")[0].strip()[:24]
        if not nick:
            continue
        res.append({"nickname": nick, "douyin_id": did,
                    "avatar": r.get("avatar") or "",
                    "status": "授权生效" if "授权生效" in t else "待处理",
                    "added_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    return res


async def pick_douyin_by_nickname(page, nickname: str, log) -> bool:
    """
    投放时选择目标抖音号（用户截图 2026-11-02 的新界面）：

      ① 点「选择抖音号」那个下拉（显示当前抖音号的地方）
      ② 在弹出的搜索框里输入昵称（占位：输入名称/ID搜索有抖音号授权关系或联盟合作的抖音号）
      ③ 列表里点中匹配的那一条
      ④ 若弹出「确认要修改抖音号吗？」由调用方点确认

    兼容旧的 ovui 下拉（找不到新界面时按老办法试）。
    """
    import asyncio as _a

    async def _say(msg: str) -> None:
        """log 可能是 async（job.log）也可能是普通函数，两种都安全。"""
        try:
            _r = log(msg)
            if hasattr(_r, "__await__"):
                await _r
        except Exception:
            pass

    if not nickname:
        return False
    kw = nickname.strip()

    async def _text() -> str:
        try:
            return str(await page.evaluate(
                """() => (document.body ? document.body.innerText : '')""") or "")
        except Exception:
            return ""

    async def _click_sel_dropdown() -> bool:
        """点「选择抖音号」那块下拉（含当前选中的抖音号名字）。"""
        try:
            pos = await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '');
                  const W = window.innerWidth, H = window.innerHeight;
                  let best = null;
                  document.querySelectorAll('div,span,button,section').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 80 || r.height < 24 || r.height > 90) return;
                    if (r.top > H * 0.45) return;      // 只在页面上半部分找
                    const t = norm(el.innerText);
                    if (!t) return;
                    const hit = t === '选择抖音号'
                        || t.indexOf('选择抖音号') === 0
                        || /官方|ID:?\\d{6,}/.test(t);
                    if (!hit) return;
                    const area = r.width * r.height;
                    if (!best || area < best.area) {
                      best = {x: Math.round(r.left + r.width / 2),
                              y: Math.round(r.top + r.height / 2), area: area};
                    }
                  });
                  return best;
                }""" )
            if pos:
                await page.mouse.click(int(pos["x"]), int(pos["y"]))
                await _a.sleep(1.6)
                await _say("  已点开「选择抖音号」下拉")
                return True
        except Exception:
            pass
        # 兜底：老结构 ovui-select
        try:
            sel = page.locator("div.ovui-select")
            n = await sel.count()
            for k in range(min(n, 8)):
                it = sel.nth(k)
                bb = await it.bounding_box()
                if not bb or bb.get("y", 999) > 320:
                    continue
                await it.click(timeout=4000)
                await _a.sleep(1.4)
                await _say("  已点开「选择抖音号」下拉（ovui）")
                return True
        except Exception:
            pass
        return False

    async def _type_search() -> bool:
        """在下拉的搜索框里输入昵称。"""
        for _try in range(1, 4):
            try:
                pos = await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '');
                      const ins = [...document.querySelectorAll('input')].filter((el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 120 || r.height < 18) return false;
                        const st = getComputedStyle(el);
                        return st.display !== 'none' && st.visibility !== 'hidden';
                      });
                      let best = null;
                      for (const el of ins) {
                        const ph = norm(el.placeholder || '');
                        const hit = ph.indexOf('输入名称') >= 0
                                 || ph.indexOf('搜索') >= 0
                                 || ph.indexOf('抖音号') >= 0;
                        if (!hit) continue;
                        const r = el.getBoundingClientRect();
                        best = {x: Math.round(r.left + r.width / 2),
                                y: Math.round(r.top + r.height / 2)};
                        break;
                      }
                      return best;
                    }""" )
                if not pos:
                    await _a.sleep(1.2)
                    continue
                await page.mouse.click(int(pos["x"]), int(pos["y"]))
                await _a.sleep(0.4)
                await page.keyboard.type(kw, delay=70)
                await _a.sleep(2.6)
                await _say("  在搜索框输入了：%s" % kw)
                return True
            except Exception as exc:
                await _say("  输入昵称失败：%s" % str(exc)[:50])
                await _a.sleep(1.0)
        return False

    async def _click_item() -> bool:
        """点列表里匹配的那一条。"""
        for _try in range(1, 4):
            try:
                pos = await page.evaluate(
                    """(kw) => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '');
                      const want = norm(kw);
                      let best = null;
                      document.querySelectorAll('div,li,span,td,tr').forEach((el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 80 || r.height < 20 || r.height > 90) return;
                        const t = norm(el.innerText);
                        if (!t || t.length > 60) return;
                        if (t.indexOf(want) < 0) return;
                        const area = r.width * r.height;
                        if (!best || area < best.area) {
                          best = {x: Math.round(r.left + Math.min(60, r.width / 3)),
                                  y: Math.round(r.top + r.height / 2), area: area};
                        }
                      });
                      return best;
                    }""", kw)
                if pos:
                    await page.mouse.click(int(pos["x"]), int(pos["y"]))
                    await _a.sleep(2.0)
                    await _say("  已点中列表里的「%s」" % kw)
                    return True
            except Exception:
                pass
            await _a.sleep(1.2)
        return False

    # ① 打开下拉
    if not await _click_sel_dropdown():
        await _say("  ⚠ 没点开「选择抖音号」下拉")
    # ② 输入搜索词
    if not await _type_search():
        await _say("  ⚠ 没找到搜索框，尝试直接点列表项")
    # ③ 点名
    if not await _click_item():
        # 再清空重搜一次（有时第一次没触发搜索）
        try:
            await page.keyboard.press("Control+A")
            await page.keyboard.type(kw, delay=60)
            await _a.sleep(2.0)
            if await _click_item():
                return True
        except Exception:
            pass
        await _say("  ⚠ 列表里没点中「%s」" % kw)
        return False

    # ④ 校验：页面上应该能看到这个昵称
    await _a.sleep(1.0)
    ok = kw in (await _text())
    if ok:
        await _say("  已选中抖音号：%s" % kw)
    return ok


async def pick_douyin_by_nick_or_id(page, nickname: str, douyin_id: str,
                                    log) -> bool:
    """
    先按**昵称**搜；搜不到再按**抖音号**搜（用户要求）。
    """
    ok = False
    if nickname:
        try:
            ok = await pick_douyin_by_nickname(page, nickname, log)
        except Exception:
            ok = False
        if ok:
            return True
    if douyin_id:
        try:
            log("  昵称没搜到，改按抖音号搜：%s" % douyin_id)
            ok = await pick_douyin_by_nickname(page, str(douyin_id), log)
        except Exception:
            ok = False
    return bool(ok)
