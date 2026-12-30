# -*- coding: utf-8 -*-
"""大千川号：按「抖音号昵称/ID」批量申请「商品全域投放权限」

流程（对齐参考软件）：
  ① 打开千川「全域投放 → 推商品」
  ② 点「选择抖音号」→ 输入昵称 → 选中该抖音号
  ③ 商品列表里找带「点此申请」的行 → 点它
  ④ 弹窗「全域投放使用授权申请」→ 读店铺名 → 点「提交申请」
  ⑤ 同一店铺只申请一次（记录到 data/qc_perm.json）
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

import inspect


class _LogShim:
    """把 async 的 job.log 包成"同步可调用"的（qc_big 内部是 log() 直接调用）。"""

    def __init__(self, fn):
        self.fn = fn

    def __call__(self, msg):
        try:
            r = self.fn(msg)
            if inspect.isawaitable(r):
                import asyncio
                try:
                    asyncio.get_running_loop().create_task(r)
                except Exception:
                    pass
        except Exception:
            pass


async def _say(fn, msg: str) -> None:
    """log 可能是 async（job.log），也可能是普通函数 —— 两种都安全。"""
    try:
        r = fn(msg) if fn else None
        if inspect.isawaitable(r):
            await r
    except Exception:
        pass


async def _maybe_await(v):
    """有些 helper 可能是同步的，await 之前先判断。"""
    return (await v) if inspect.isawaitable(v) else v



FILE = config.DATA_DIR / "qc_perm.json"


# ------------------------------------------------------------------ 记录
def _read() -> Dict[str, Any]:
    try:
        if not FILE.is_file():
            return {"applied": []}
        doc = json.loads(FILE.read_text(encoding="utf-8"))
        if isinstance(doc, list):
            return {"applied": doc}
        doc.setdefault("applied", [])
        return doc
    except Exception:
        return {"applied": []}


def _write(doc: Dict[str, Any]) -> None:
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(FILE))
    except Exception:
        pass


def applied_stores() -> List[str]:
    return [str(x) for x in (_read().get("applied") or [])]


def mark_applied(store: str) -> None:
    store = str(store or "").strip()
    if not store:
        return
    doc = _read()
    lst = doc.setdefault("applied", [])
    if store not in lst:
        lst.append(store)
    doc["updated_at"] = time.time()
    _write(doc)


# ------------------------------------------------------------------ 申请
async def apply_permissions(page, nickname: str, log, limit: int = 30) -> Dict[str, Any]:
    """
    在「推商品」页里，按昵称选中抖音号后，把所有「点此申请」的商品店铺都申请一遍。
    返回 {ok, applied:[店铺], skipped:[店铺], failed:[{store,why}]}
    """
    import asyncio

    from core.qc_big import pick_douyin_by_nickname

    say = log or (lambda m: None)
    res = {"ok": False, "applied": [], "skipped": [], "failed": [], "note": ""}
    have = set(applied_stores())

    # ① 选抖音号（昵称）
    if nickname:
        try:
            ok_pick = await _maybe_await(
            pick_douyin_by_nickname(page, nickname, _LogShim(say)))
            if ok_pick:
                await _say(say, "  已选中抖音号：%s" % nickname)
            else:
                await _say(say, "  ⚠ 没选中抖音号「%s」，按页面当前选中的继续" % nickname)
        except Exception as exc:
            await _say(say, "  ⚠ 选抖音号出错：%s" % str(exc)[:70])
    await asyncio.sleep(1.5)

    # ② 逐行找「点此申请」
    for rnd in range(1, limit + 1):
        try:
            hit = await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\\\s+/g, '');
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    return r.width > 8 && r.height > 8;
                  };
                  let best = null;
                  document.querySelectorAll('a,span,button,div').forEach((el) => {
                    if (!vis(el)) return;
                    if (norm(el.innerText) !== '点此申请') return;
                    const r = el.getBoundingClientRect();
                    if (!best || r.top < best.top) {
                      best = {x: Math.round(r.left + r.width / 2),
                              y: Math.round(r.top + r.height / 2), top: r.top};
                    }
                  });
                  return best;
                }""" )
        except Exception:
            hit = None
        if not hit:
            res["note"] = "没有更多「点此申请」了"
            break

        try:
            await page.mouse.click(int(hit["x"]), int(hit["y"]))
            await asyncio.sleep(2.2)
        except Exception as exc:
            res["failed"].append({"store": "", "why": str(exc)[:60]})
            continue

        # ③ 弹窗里读店铺 + 点「提交申请」
        store = ""
        try:
            store = str(await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\\\s+/g, ' ').trim();
                  const t = norm(document.body.innerText);
                  const m = t.match(/店铺[:：]?\\s*([^\\s，,。]{2,24})/);
                  return m ? m[1] : '';
                }""" ) or "")
        except Exception:
            store = ""
        if store and store in have:
            res["skipped"].append(store)
            await _say(say, "  ⏭ 店铺「%s」之前申请过了，跳过" % store)
        else:
            clicked = False
            for txt in ("提交申请", "提交", "确定", "确认"):
                try:
                    loc = page.get_by_text(txt, exact=True)
                    if await loc.count():
                        await loc.first.click(timeout=4000)
                        clicked = True
                        await _say(say, "  已点「%s」%s"
                                  % (txt, ("（店铺：%s）" % store) if store else ""))
                        break
                except Exception:
                    continue
            if clicked:
                if store:
                    mark_applied(store)
                res["applied"].append(store or "(未读到店铺)")
            else:
                res["failed"].append({"store": store, "why": "没找到提交按钮"})
        await asyncio.sleep(1.5)
        try:
            await page.keyboard.press("Escape")
            await asyncio.sleep(0.6)
        except Exception:
            pass

    res["ok"] = bool(res["applied"])
    return res
