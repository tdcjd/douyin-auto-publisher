# -*- coding: utf-8 -*-
"""
千川投放任务队列（独立功能，需求：三个页签 + 队列 + 并发2 + 重试/停止）。

· 任务持久化到 data/qctasks.json（最多保留 200 条）
· 并发 2 个千川窗口
· 每条任务：排队 -> 投放中 -> 成功/失败/已停止
· 失败自动重试 1 次（用户要求"先做着"，先给 1 次）
· 登录失效 / 到达上限 -> 标记账号 + 任务失败（不再重试）
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

TASKS_FILE = config.DATA_DIR / "qctasks.json"
MAX_KEEP = 200
MAX_LOG = 200
CONCURRENCY = 2

# ── 浏览器管理器由 app.py 注入（不要自己 new，否则 profile 锁冲突）──
_BROWSERS = {"bm": None}


def set_browsers(bm) -> None:
    _BROWSERS["bm"] = bm


def _get_browsers():
    bm = _BROWSERS.get("bm")
    if bm is None:
        raise RuntimeError("千川任务队列还没拿到浏览器管理器（请重启程序）")
    return bm


_lock = threading.RLock()


def _load() -> List[Dict[str, Any]]:
    try:
        if TASKS_FILE.is_file():
            data = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
    except Exception:
        pass
    return []


def _save(items: List[Dict[str, Any]]) -> None:
    try:
        TASKS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = TASKS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(items[-MAX_KEEP:], ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(TASKS_FILE)
    except Exception:
        pass


def list_tasks() -> List[Dict[str, Any]]:
    with _lock:
        return list(reversed(_load()))     # 新的在前


def get(task_id: str) -> Optional[Dict[str, Any]]:
    with _lock:
        for t in _load():
            if t.get("id") == task_id:
                return t
    return None


def _log(task_id: str, msg: str) -> None:
    with _lock:
        items = _load()
        for t in items:
            if t.get("id") == task_id:
                logs = t.setdefault("log", [])
                logs.append("[%s] %s" % (time.strftime("%H:%M:%S"), msg))
                if len(logs) > MAX_LOG:
                    del logs[: len(logs) - MAX_LOG]
                t["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                break
        _save(items)


def _unlock_browsers() -> None:
    """开始新任务前解除「禁止开新窗口」的闸（强制停止时会上闸）。"""
    try:
        bm = _BROWSERS.get("bm")
        if bm is not None:
            bm.block_new_windows(False)
    except Exception:
        pass


def create(account_id: str, roi: float = 0, budget: float = 0,
           source: str = "manual", kind: str = "small",
           small_nickname: str = "",
           small_douyin_id: str = "",
           dry_run: bool = False,
           count: int = 1) -> Dict[str, Any]:
    _unlock_browsers()
    with _lock:
        items = _load()
        task = {
            "id": "qc_" + uuid.uuid4().hex[:10],
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "status": "queued",
            "account_id": account_id,
            # kind=small 小千川号（自己作品）；kind=big 大千川号（给小千川号作品投）
            "kind": "big" if str(kind).lower() == "big" else "small",
            "small_nickname": (small_nickname or "").strip(),
            "small_douyin_id": (small_douyin_id or "").strip(),
            "roi": float(roi or 0),
            "budget": float(budget or 0),
            "dry_run": bool(dry_run),
            "count": max(1, int(count or 1)),
            "source": source,
            "product_title": "",
            "plan_name": "",
            "report": {},
            "message": "",
            "tries": 0,
            "log": ["[%s] 已提交，排队中…" % time.strftime("%H:%M:%S")],
        }
        items.append(task)
        _save(items)
    _kick()
    return task


def stop(task_id: str) -> bool:
    with _lock:
        items = _load()
        for t in items:
            if t.get("id") != task_id:
                continue
            if t.get("status") in ("queued", "running"):
                t["stop_requested"] = True
                if t["status"] == "queued":
                    t["status"] = "stopped"
                    t["message"] = "已取消"
                _log(task_id, "已请求停止")
                return True
    return False


def delete(task_id: str) -> bool:
    """删掉一条任务记录（运行中的不允许删）。"""
    with _lock:
        items = _load()
        keep = []
        removed = False
        for t in items:
            if t.get("id") == task_id:
                if t.get("status") == "running":
                    return False
                removed = True
                continue
            keep.append(t)
        if removed:
            _save(keep)
        return removed


def clear_finished() -> int:
    """一键清空所有已结束的记录（成功/失败/已停止）。"""
    with _lock:
        items = _load()
        keep = [t for t in items
                if t.get("status") in ("queued", "running")]
        removed = len(items) - len(keep)
        if removed:
            _save(keep)
        return removed


def retry(task_id: str) -> bool:
    _unlock_browsers()
    with _lock:
        items = _load()
        for t in items:
            if t.get("id") != task_id:
                continue
            t["status"] = "queued"
            t["stop_requested"] = False
            t["message"] = ""
            t["tries"] = 0
            _log(task_id, "重新排队")
            _save(items)
            _kick()
            return True
    return False


# ────────────────────────── 执行 ──────────────────────────
_running: Dict[str, bool] = {}
_thread_started = {"v": False}


def _kick() -> None:
    """启动后台调度线程（只启动一次）。"""
    global _thread_started
    with _lock:
        if _thread_started["v"]:
            return
        _thread_started["v"] = True
    th = threading.Thread(target=_scheduler, name="qc-scheduler", daemon=True)
    th.start()


def _scheduler() -> None:
    while True:
        try:
            with _lock:
                items = _load()
                queued = [t for t in items if t.get("status") == "queued"]
            for t in queued:
                if len(_running) >= CONCURRENCY:
                    break
                if t["id"] in _running:
                    continue
                _running[t["id"]] = True
                threading.Thread(target=_run_one, args=(t["id"],),
                                 name="qc-" + t["id"], daemon=True).start()
        except Exception:
            pass
        time.sleep(2.0)


def _run_one(task_id: str) -> None:
    from core import store
    from core.qianchuan import (QianchuanClient, QCError, QCLimitReached,
                                QCLoginExpired, QCNoRetry)

    def _set(**kw):
        with _lock:
            items = _load()
            for t in items:
                if t.get("id") == task_id:
                    t.update(kw)
                    t["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    break
            _save(items)

    def _stopped() -> bool:
        with _lock:
            for t in _load():
                if t.get("id") == task_id:
                    return bool(t.get("stop_requested"))
        return False

    try:
        task = get(task_id) or {}
        acc_id = task.get("account_id") or ""
        if not acc_id:
            _set(status="failed", message="没选千川号")
            return
        _set(status="running")
        _log(task_id, "开始投放（ROI=%g，预算=%g）"
             % (task.get("roi") or 0, task.get("budget") or 0))

        from core.browser import BrowserManager
        from core.runner import RUNNER

        _bm = _get_browsers()

        class _Cancel:
            is_set = staticmethod(lambda: _stopped())

        _kind = (task.get("kind") or "small").lower()
        _nick = (task.get("small_nickname") or "").strip()
        if _kind == "big":
            _log(task_id, "大千川号 → 投放小千川号「%s」" % (_nick or "?"))
        _dry = bool(task.get("dry_run"))
        if _dry:
            _log(task_id, "🧪 演练模式：只填表单，不点发布")
        # ★ 目标投放号：昵称优先，没有就给抖音号（qc_big 会先按昵称搜再按号搜）
        _dyid = (task.get("small_douyin_id") or "").strip()
        if _nick:
            _log(task_id, "目标投放号：%s（%s）" % (_nick, _dyid or "无私ID"))
        _cnt = max(1, int(task.get("count") or 1))
        if _cnt > 1:
            _log(task_id, "这一组要投 %d 个商品（一个一个投）" % _cnt)
        # ★ 用户要求（2026-11-02）：多商品投放时，
        #   每投完一个 → **关窗口** → **重新开一个新窗口** 再投下一个；
        #   全部投完后把这个千川窗口关掉。
        res = {}
        _done = 0
        _last = {}
        for _i in range(_cnt):
            if _stopped():
                _log(task_id, "已请求停止，剩余商品不再投放")
                break
            if _cnt > 1:
                _log(task_id, "")
                _log(task_id, "======== 第 %d/%d 个商品 ========" % (_i + 1, _cnt))
            try:
                _log(task_id, "  打开新的千川窗口…")
                ctx, page = RUNNER.run(_bm.open_context(acc_id), timeout=120)
                client = QianchuanClient(page, ctx, lambda m: _log(task_id, m),
                                         account_id=acc_id)
                _r = RUNNER.run(
                    client.run_campaign(roi=task.get("roi") or 0,
                                        budget=task.get("budget") or 0,
                                        cancel=_Cancel(),
                                        dry_run=_dry,
                                        product_index=_i,
                                        douyin_nickname=(_nick or _dyid)),
                    timeout=900)
                _last = _r or {}
                _done += 1
                _log(task_id, "  ✅ 第 %d/%d 个完成：%s"
                     % (_i + 1, _cnt, (_last.get("product_title") or "")[:40]))
            except Exception as exc:
                _log(task_id, "  ⚠ 第 %d/%d 个失败：%s"
                     % (_i + 1, _cnt, str(exc)[:100]))
            finally:
                # ★ 每投完一个都关窗口（下一个会重新开）
                #   关之前先等 10 秒，避免「刚点发布就关窗口」
                try:
                    _log(task_id, "  等 10 秒再关窗口（让提交走完）…")
                    RUNNER.run(__import__("asyncio").sleep(10), timeout=30)
                except Exception:
                    pass
                try:
                    _log(task_id, "  关闭千川窗口…")
                    RUNNER.run(_bm.close_context(acc_id, force=True), timeout=60)
                except Exception as exc:
                    _log(task_id, "  （关窗口失败：%s）" % str(exc)[:50])
        res = dict(_last or {})
        res["count_done"] = _done
        res["count_total"] = _cnt
        res["ok"] = _done > 0
        if _cnt > 1:
            _log(task_id, "本轮共完成 %d/%d 个商品" % (_done, _cnt))
        _set(status="success",
             product_title=res.get("product_title") or "",
             plan_name=(res.get("product_title") or "")[:16],
             report=res.get("report") or {},
             dry_run=bool(res.get("dry_run")),
             message=("演练完成（未发布）" if res.get("dry_run") else "投放成功"))
        _log(task_id, "✅ 投放成功：%s" % (res.get("product_title") or "")[:30])
    except QCLoginExpired as exc:
        _log(task_id, "❌ 登录失效：%s" % str(exc)[:80])
        _set(status="failed", message="登录失效，请重新扫码")
        try:
            store.update_account((get(task_id) or {}).get("account_id") or "",
                                 status="need_login", status_text="需要重新登录")
        except Exception:
            pass
    except QCLimitReached as exc:
        _log(task_id, "⛔ 到达上限：%s" % str(exc)[:80])
        _set(status="failed", message="已达到上限")
        try:
            store.update_account((get(task_id) or {}).get("account_id") or "",
                                 qc_limit=True)
        except Exception:
            pass
    except QCNoRetry as exc:
        # ★ 这类失败重跑也没用，直接失败，不浪费时间
        msg = str(exc)[:120]
        _log(task_id, "❌ 失败（不重试）：%s" % msg)
        _set(status="failed", message=msg)
    except Exception as exc:
        msg = str(exc)[:120]
        _log(task_id, "❌ 失败：%s" % msg)
        task = get(task_id) or {}
        tries = int(task.get("tries") or 0) + 1
        # 用户反馈：失败后重头再来很浪费（前面步骤都白跑）
        # 改成不自动重试，失败就停，需要时手动点「再投一次」
        if False and tries < 2 and not _stopped():
            _set(status="queued", tries=tries, message="失败，自动重试一次")
            _log(task_id, "↻ 自动重试（第 %d 次）" % tries)
        else:
            _set(status="failed", tries=tries, message=msg)
    finally:
        _running.pop(task_id, None)
        try:
            _get_browsers()._ = None      # 占位（保持接口一致）
        except Exception:
            pass
