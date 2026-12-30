# -*- coding: utf-8 -*-
"""
小千川投放助手 —— 任务执行器。

用户要求（2026-10-27）：
  · 多账号
  · 参数先固定（第 1 个商品、第 1 个视频、计划名=商品名、ROI/预算默认 99/300）
  · 每个千川号可以**选择投放多少个作品**（填 N 就投 N 个）
  · 每个作品投放成功后 **不关窗口**，回主页刷新，再投下一个
  · 弹窗处理跟主体项目一致（引导弹窗 / 广告弹窗 / 确认发布）
"""
from __future__ import annotations

import asyncio
import threading
import time
import traceback
import uuid
from typing import Any, Dict, List, Optional, Tuple

from . import bootstrap

bootstrap.init()

import config                                    # noqa: E402
from core import store                           # noqa: E402
from core.browser import BrowserManager          # noqa: E402
from core.qianchuan import (QCError, QCLimitReached,
                            QCLoginExpired, QCNoRetry, QianchuanClient)  # noqa: E402
from core.runner import RUNNER                   # noqa: E402

_LOCK = threading.RLock()
_TASKS: Dict[str, Dict[str, Any]] = {}
_BM: Optional[BrowserManager] = None
_STOP = threading.Event()


def browsers() -> BrowserManager:
    global _BM
    if _BM is None:
        _BM = BrowserManager()
    return _BM


def _now() -> str:
    return time.strftime("%H:%M:%S")


def _new_task(account_id: str, roi: float, budget: float, works: int) -> Dict[str, Any]:
    t = {
        "id": "mini_" + uuid.uuid4().hex[:8],
        "account_id": account_id,
        "roi": float(roi or config.QC_ROI_DEFAULT),
        "budget": float(budget or config.QC_BUDGET_DEFAULT),
        "works": max(1, int(works or 1)),
        "done": 0,
        "status": "queued",
        "message": "排队中",
        "log": ["[%s] 已提交（要投 %d 个作品）" % (_now(), max(1, int(works or 1)))],
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "finished_at": 0,
    }
    with _LOCK:
        _TASKS[t["id"]] = t
    return t


def list_tasks() -> List[Dict[str, Any]]:
    with _LOCK:
        return sorted(_TASKS.values(), key=lambda x: x["created_at"], reverse=True)


def get_task(tid: str) -> Optional[Dict[str, Any]]:
    with _LOCK:
        return _TASKS.get(tid)


def log(tid: str, msg: str) -> None:
    with _LOCK:
        t = _TASKS.get(tid)
        if t is not None:
            t["log"].append("[%s] %s" % (_now(), msg))
            if len(t["log"]) > 800:
                del t["log"][:200]


def _set(tid: str, **kw) -> None:
    with _LOCK:
        t = _TASKS.get(tid)
        if t is not None:
            t.update(kw)


def start(account_id: str, roi: float = 0, budget: float = 0,
          works: int = 1) -> Dict[str, Any]:
    _STOP.clear()
    t = _new_task(account_id, roi, budget, works)
    threading.Thread(target=_run_thread, args=(t["id"],), daemon=True).start()
    return t


def stop_all() -> int:
    _STOP.set()
    n = 0
    with _LOCK:
        for t in _TASKS.values():
            if t["status"] in ("queued", "running"):
                n += 1
    return n


def _run_thread(tid: str) -> None:
    try:
        RUNNER.run(_run(tid), timeout=3600)
    except Exception as exc:
        log(tid, "❌ 未预期的错误：%s" % str(exc)[:160])
        _set(tid, status="failed", message=str(exc)[:80],
             finished_at=time.time())


async def _run(tid: str) -> None:
    t = get_task(tid) or {}
    acc_id = t.get("account_id") or ""
    works = int(t.get("works") or 1)
    roi = float(t.get("roi") or 0)
    budget = float(t.get("budget") or 0)
    if not acc_id:
        _set(tid, status="failed", message="没选千川号")
        return
    acc = store.get_account(acc_id) or {}
    name = acc.get("display_name") or acc.get("nickname") or acc_id
    log(tid, "开始：%s（ROI=%g，预算=%g，作品 %d 个）"
        % (name, roi, budget, works))
    _set(tid, status="running", message="运行中")

    bm = browsers()
    ctx = None
    closed = False
    try:
        ctx, page = await bm.open_context(acc_id)
        client = QianchuanClient(page, ctx, lambda m: log(tid, m),
                                 account_id=acc_id)

        for i in range(1, works + 1):
            if _STOP.is_set():
                log(tid, "⏹ 已停止")
                _set(tid, status="stopped", message="已手动停止")
                return
            log(tid, "———— 第 %d/%d 个作品 ————" % (i, works))
            # 每次都从千川首页开始（第 1 次是打开；后面是回首页刷新）
            try:
                await page.goto(config.QC_HOME, wait_until="domcontentloaded",
                                timeout=60000)
                await asyncio.sleep(4)
                await page.reload(wait_until="domcontentloaded", timeout=60000)
                await asyncio.sleep(3)
            except Exception as exc:
                log(tid, "  打开/刷新千川首页失败：%s" % str(exc)[:60])

            class _Cancel:
                is_set = staticmethod(lambda: _STOP.is_set())

            try:
                res = await client.run_campaign(roi=roi, budget=budget,
                                                cancel=_Cancel())
                log(tid, "  ✅ 第 %d 个作品投放成功：%s"
                    % (i, (res.get("product_title") or "")[:30]))
                _set(tid, done=i, message="已投 %d/%d 个" % (i, works))
            except QCNoRetry as exc:
                log(tid, "  ❌ 第 %d 个作品失败（不重试）：%s" % (i, str(exc)[:100]))
                _set(tid, done=i, message="第 %d 个失败" % i)
            except QCLimitReached as exc:
                log(tid, "  ⛔ 到达平台上限：%s" % str(exc)[:100])
                _set(tid, status="failed", message="达到上限")
                return
            except QCLoginExpired as exc:
                log(tid, "  ❌ 登录失效：%s" % str(exc)[:100])
                try:
                    store.update_account(acc_id, status="need_login",
                                         status_text="需要重新登录")
                except Exception:
                    pass
                _set(tid, status="failed", message="登录失效，请重新扫码")
                return
            except QCError as exc:
                log(tid, "  ❌ 第 %d 个作品失败：%s" % (i, str(exc)[:100]))
                _set(tid, done=i, message="第 %d 个失败" % i)
            except Exception as exc:
                log(tid, "  ❌ 第 %d 个作品异常：%s" % (i, str(exc)[:100]))
                _set(tid, done=i, message="第 %d 个异常" % i)
            # ★ 不关窗口，直接进入下一轮（用户要求）
            if i < works:
                log(tid, "  窗口保持打开，准备投下一个…")
                await asyncio.sleep(2)

        _set(tid, status="success", message="完成：投了 %d 个作品" % works,
             finished_at=time.time())
        log(tid, "🎉 全部完成（%d 个作品）" % works)

    except Exception as exc:
        log(tid, "❌ 出错：%s" % str(exc)[:140])
        _set(tid, status="failed", message=str(exc)[:80], finished_at=time.time())
        try:
            log(tid, traceback.format_exc()[-600:])
        except Exception:
            pass
    finally:
        # 全部结束后关窗口（省内存）
        try:
            await bm.close_context(acc_id, force=True)
            closed = True
        except Exception:
            pass
        if closed:
            log(tid, "已关闭千川窗口")


# ---------------------------------------------------------------------------
# 登录（做成任务，日志可见）
# ---------------------------------------------------------------------------
def start_login() -> Dict[str, Any]:
    """新建一个千川号槽位，并在后台扫码登录（进度写进任务日志）。"""
    _STOP.clear()
    with _LOCK:
        t = {
            "id": "mini_" + uuid.uuid4().hex[:8],
            "account_id": "",
            "kind": "login",
            "roi": 0, "budget": 0, "works": 1, "done": 0,
            "status": "running",
            "message": "等待扫码",
            "log": ["[%s] 正在打开巨量千川登录页…（请看屏幕上弹出的窗口）" % _now()],
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": 0,
        }
        _TASKS[t["id"]] = t
    threading.Thread(target=_login_thread, args=(t["id"],), daemon=True).start()
    return t


def _login_thread(tid: str) -> None:
    try:
        RUNNER.run(_login(tid), timeout=900)
    except Exception as exc:
        log(tid, "❌ 登录出错：%s" % str(exc)[:160])
        _set(tid, status="failed", message=str(exc)[:80],
             finished_at=time.time())


async def _login(tid: str) -> None:
    bm = browsers()
    aid = ""
    acc = None
    try:
        acc = store.add_account(nickname="", status="logging_in",
                                note="千川号", roles=["qianchuan"])
        aid = acc["id"]
        _set(tid, account_id=aid)
        log(tid, "已创建槽位 %s" % aid)
        ctx, page = await bm.open_context(aid)
        log(tid, "窗口已打开，正在进入巨量千川…")
        client = QianchuanClient(page, ctx, lambda m: log(tid, m),
                                 account_id=aid)
        try:
            await page.goto(config.QC_HOME, wait_until="domcontentloaded",
                            timeout=60000)
            await asyncio.sleep(4)
            log(tid, "当前页面：%s" % (page.url or "")[:80])
        except Exception as exc:
            log(tid, "打开千川首页失败：%s" % str(exc)[:70])

        # ★ 自动切到「抖音扫码」：登录页底部有一排小图标，第一个就是抖音
        switched = False
        for sel in ("span.icon.douyin", ".account-center-oauth-list .icon.douyin",
                    ".login-type .douyin"):
            try:
                loc = page.locator(sel).first
                if await loc.count():
                    await loc.scroll_into_view_if_needed(timeout=3000)
                    await loc.click(timeout=5000)
                    switched = True
                    log(tid, "已点「抖音」图标，切到扫码模式")
                    await asyncio.sleep(3)
                    break
            except Exception:
                continue
        if not switched:
            log(tid, "（没找到抖音图标，请在窗口里自己点一下底部的抖音图标）")

        if await client.is_logged_in():
            log(tid, "✅ 已经是登录状态")
        else:
            log(tid, "⚠ 还没登录 —— 请在弹出的窗口里点「抖音登录」扫码"
                     "（窗口会一直开着，最多等 5 分钟）")
            ok = False
            for i in range(100):
                if _STOP.is_set():
                    log(tid, "⏹ 已停止登录")
                    _set(tid, status="stopped", message="已停止")
                    store.update_account(aid, status="need_login",
                                         status_text="未完成登录")
                    return
                await asyncio.sleep(3)
                try:
                    ok = await client.is_logged_in()
                except Exception:
                    ok = False
                if ok:
                    break
                if i and i % 10 == 0:
                    log(tid, "  仍在等待扫码…（已等 %d 秒）" % (i * 3))
            if not ok:
                log(tid, "❌ 等了 5 分钟还没扫码 —— 这次先不算登录")
                _set(tid, status="failed", message="等待扫码超时")
                store.update_account(aid, status="need_login",
                                     status_text="未完成登录")
                return

        # ★ 头像/昵称：页面刚登录完可能还没渲染，重试几次
        info = {}
        for _try in range(1, 5):
            try:
                await asyncio.sleep(2.0)
                info = await client.capture_profile() or {}
            except Exception as exc:
                log(tid, "（读资料第 %d 次失败：%s）" % (_try, str(exc)[:50]))
                info = {}
            if info.get("nickname") and info.get("avatar"):
                break
            if info.get("nickname") or info.get("avatar"):
                log(tid, "  资料还差一项，再试一次…")
        log(tid, "  读到资料：昵称=%r 头像=%s"
            % (info.get("nickname"), "有" if info.get("avatar") else "无"))
        name = (info.get("nickname") or info.get("display_name") or "千川号")
        upd = {"status": "logged_in", "status_text": "已登录",
               "display_name": name}
        if info.get("advertiser_id"):
            upd["advertiser_id"] = info["advertiser_id"]
        _av = (info.get("avatar") or info.get("avatar_url")
               or info.get("avatar_path") or "")
        if _av:
            upd["avatar"] = _av
            upd["avatar_url"] = _av
        store.update_account(aid, **upd)
        _set(tid, status="success", message="已登录：%s" % name,
             finished_at=time.time())
        log(tid, "✅ 登录成功：%s" % name)
    except Exception as exc:
        log(tid, "❌ %s" % str(exc)[:140])
        _set(tid, status="failed", message=str(exc)[:80],
             finished_at=time.time())
        try:
            if aid:
                store.update_account(aid, status="need_login",
                                     status_text="登录失败")
        except Exception:
            pass
        raise
    finally:
        # ★ 登录窗口立刻关掉（登录态已经存进 profile）
        try:
            if aid:
                await bm.close_context(aid, force=True)
                log(tid, "已关闭登录窗口")
        except Exception:
            pass


def check_account(aid: str) -> Tuple[bool, str]:
    """检测登录态（打开窗口看一眼，然后关掉）。"""
    async def _do() -> Tuple[bool, str]:
        bm = browsers()
        try:
            ctx, page = await bm.open_context(aid)
            client = QianchuanClient(page, ctx, lambda m: None, account_id=aid)
            try:
                await page.goto(config.QC_HOME, wait_until="domcontentloaded",
                                timeout=60000)
                await asyncio.sleep(3.5)
            except Exception:
                pass
            ok = await client.is_logged_in()
            if ok:
                info = {}
                try:
                    info = await client.capture_profile()
                except Exception:
                    info = {}
                name = info.get("nickname") or info.get("display_name") or ""
                upd: Dict[str, Any] = {"status": "logged_in",
                                       "status_text": "已登录"}
                if name:
                    upd["display_name"] = name
                if info.get("avatar_path"):
                    upd["avatar"] = info["avatar_path"]
                store.update_account(aid, **upd)
                return True, "已登录：%s" % (name or aid)
            store.update_account(aid, status="need_login",
                                 status_text="需要重新扫码")
            return False, "未登录，请重新扫码"
        finally:
            try:
                await bm.close_context(aid, force=True)
            except Exception:
                pass

    return RUNNER.run(_do(), timeout=200)
