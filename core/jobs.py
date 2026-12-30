# -*- coding: utf-8 -*-
"""
任务管理：新增账号登录、账号检测、发布、打开窗口，全部是"任务"。

* 每个任务有独立的 threading.Event 作为停止开关（线程安全，Flask 线程里也能 set）。
* 发布任务按账号拆成子任务跑在同一个 asyncio 循环里 → 天然并发、各自独立窗口。
* 日志实时写进 job.logs，前端轮询展示。
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from core.errors import CartRejected, SkipWork, CartLimitExceeded
import config
from core import store
from core.errors import LoginExpired
from core.browser import BrowserManager
from core.douyin import DouyinClient, DouyinError, Stopped
from core.runner import AsyncLoopThread
from core import template as _tplmod     # 静态导入，确保 pyinstaller 打进 exe
from core import tts as _ttsmod


# ★ 2026-11-04：_run_pickcart_run / _run_fangpin / _run_picks_batch 里
#   会 `except DoubaoQuotaExceeded`，但只在个别函数内部 import 过 → NameError。
#   这里在模块级兜底（导入失败就给个同名异常类，绝不再炸）。
try:
    from core.doubao_web import DoubaoQuotaExceeded  # noqa: F401
except Exception:  # pragma: no cover
    class DoubaoQuotaExceeded(Exception):  # type: ignore
        pass




def _fit_tts_audio(video, audio, log=None, target=None):
    """口播语音比视频长 → 加速音频去适配（视频时长为主；指定了成品时长就按它）。"""
    try:
        from core import videoopt as _v
        dv = float(target or 0) or _v.probe_duration(video)
        da = _v.probe_duration(audio)
        if dv > 0.5 and da > dv * 1.02:
            new = _v.fit_audio_to_duration(audio, dv)
            if log:
                log("  口播 %.2f 秒 > 视频 %.2f 秒 → 口播加速到 %.2f 秒"
                    % (da, dv, _v.probe_duration(new)))
            return new, dv
    except Exception as exc:
        if log:
            log("  ⚠ 口播适配视频时长失败（按原速）：%s" % str(exc)[:80])
    return audio, 0.0


def _vo_probe_duration(path) -> float:
    """测音频时长（秒）；失败返回 0。"""
    try:
        from core import videoopt as _vo
        return float(_vo.probe_duration(path))
    except Exception:
        return 0.0

def _urlhost(url: str) -> str:
    """从 URL 取 host（失败返回空串）"""
    try:
        from urllib.parse import urlparse
        return urlparse(str(url or "")).netloc
    except Exception:
        return ""


class _SkipAudioFetch(Exception):
    """内部用：音频已经处理好（本地音频路径），跳过再次取音频。"""


def _rotate_log_file(path, keep: int = 3) -> None:
    """日志按大小轮转：jobs.log -> jobs.log.1 -> ... 最多保留 keep 份。

    比"读进内存截断重写"快得多，也不会丢掉整段历史（旧文件还在）。
    """
    try:
        from pathlib import Path as _P
        p = _P(path)
        if not p.is_file():
            return
        for i in range(keep - 1, 0, -1):
            src = p.with_name(p.name + ".%d" % i)
            dst = p.with_name(p.name + ".%d" % (i + 1))
            if src.is_file():
                try:
                    if dst.is_file():
                        dst.unlink()
                    src.rename(dst)
                except Exception:
                    pass
        try:
            first = p.with_name(p.name + ".1")
            if first.is_file():
                first.unlink()
            p.rename(first)
        except Exception:
            pass
    except Exception:
        pass


class Job:

    def __init__(self, kind: str, account_id: str = "", nickname: str = "", title: str = "") -> None:
        self.id = "job_" + uuid.uuid4().hex[:10]
        self.kind = kind                  # login / publish / check / open
        self.account_id = account_id
        self.nickname = nickname
        self.title = title
        self.post_type = "video"          # video / image / text
        self.publish_mode = config.MODE_PARALLEL
        self.source = ""                  # manual=控制台 / agent=智能体
        self.login_kind = ""              # login 任务专用：publish / buyin
        self.prefer_role = ""             # 打开窗口时优先按哪个角色开
        self.result: Optional[Dict[str, Any]] = None   # 生成类任务产出（视频文件信息）
        self.cart = ""                    # 要挂到作品上的商品链接（购物车）
        self.cart_added = None            # None=没要求挂 / True=挂上了 / False=没挂上
        self.cart_note = ""               # 购物车没挂上的原因
        self.next_at: float = 0.0     # 下一条预计发布时间（时间戳）
        self.status = "pending"           # pending/running/success/failed/stopped
        self.progress = 0
        self.message = ""
        self.logs: List[Dict[str, Any]] = []
        self.created_at = time.time()
        self.finished_at: Optional[float] = None
        self.screenshot = ""
        self.cancel = threading.Event()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    def _to_file(self, text: str) -> None:
        """把日志同时写进 data/logs/jobs.log —— 出问题时开发者能直接读到."""
        try:
            d = config.LOG_DIR
            d.mkdir(parents=True, exist_ok=True)
            f = d / "jobs.log"
            # ★ 2026-11-15 工程债：日志改为"按大小轮转"（jobs.log.1/.2/.3）
            #   原来是把 5MB 文件读进内存截断重写，既慢又会丢历史。
            try:
                if f.is_file() and f.stat().st_size > 5 * 1024 * 1024:
                    _rotate_log_file(f, keep=3)
            except Exception:
                pass
            with open(f, "a", encoding="utf-8") as fh:
                fh.write("[%s][%s] %s\n"
                         % (time.strftime("%Y-%m-%d %H:%M:%S"),
                            str(getattr(self, "id", ""))[:14], text))
        except Exception:
            pass

    def log(self, msg: str) -> None:
        text = str(msg)
        self._to_file(text)
        # ★ 给看门狗用：最后一次有进展的时间
        try:
            self.last_ts = time.time()
            self.wd_warned = 0
        except Exception:
            pass
        with self._lock:
            self.logs.append({"t": time.time(), "msg": text})
            if len(self.logs) > 500:
                del self.logs[:-500]
        self.message = text
        self.last_ts = time.time()
        self.wd_warned = 0

    def set(self, **fields: Any) -> None:
        for k, v in fields.items():
            setattr(self, k, v)

    def to_dict(self, with_logs: bool = True) -> Dict[str, Any]:
        data = {
            "id": self.id,
            "next_at": float(getattr(self, "next_at", 0) or 0),
            "kind": self.kind,
            "kind_text": {
                "login": "登录账号",
                "publish": "发布作品",
                "check": "检测账号",
                "open": "打开窗口",
                "generate": "AI 生成视频",
                "ffmpeg": "安装 ffmpeg",
                "product": "百应选品",
                "doubao": "豆包网页版生成",
                "picks": "选品抓取",
                "oneclick": "一键运行",
                "pipeline": "一键成片",
            }.get(self.kind, self.kind),
            "account_id": self.account_id,
            "nickname": self.nickname,
            "title": self.title,
            "post_type": self.post_type,
            "post_type_text": config.POST_TYPE_LABELS.get(self.post_type, self.post_type),
            "publish_mode": self.publish_mode,
            "publish_mode_text": config.PUBLISH_MODE_LABELS.get(self.publish_mode, ""),
            "source": self.source,
            "status": self.status,
            "status_text": {
                "pending": "排队中",
                "running": "进行中",
                "success": "成功",
                "failed": "失败",
                "stopped": "已停止",
            }.get(self.status, self.status),
            "progress": self.progress,
            "message": self.message,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "screenshot": self.screenshot,
            "log_count": len(self.logs),
            "result": self.result,
            # ★ 2026-11-17：失败/停止的工作台任务可以单个重跑
            "can_rerun": bool(getattr(self, "rerun_payload", None))
                         and self.status in ("failed", "stopped"),
        }
        if with_logs:
            data["logs"] = list(self.logs)
        return data


class _BrowserSlot:
    """`async with self._browser_slot(job):` 用的小工具。"""

    def __init__(self, mgr, job=None):
        self.mgr = mgr
        self.job = job
        self.gate = None

    async def __aenter__(self):
        self.gate = self.mgr._browser_gate()
        if self.gate is not None:
            await self.gate.acquire()
        try:
            await self.mgr._stagger(self.job)
        except Exception:
            # 错开那步失败了也要把闸还回去，不然会死锁
            if self.gate is not None:
                self.gate.release()
                self.gate = None
            raise
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if self.gate is not None:
            self.gate.release()
            self.gate = None
        return False


class JobManager:
    _tpl_holes = {}   # 模板画中画位置缓存

    def __init__(self, runner: AsyncLoopThread, browsers: BrowserManager) -> None:
        # 目标号音频序号（进程内存，最可靠；同时尽量写回文件）
        self._audio_seq = {}
        self.runner = runner
        self.browsers = browsers
        self._jobs: Dict[str, Job] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # 查
    # ------------------------------------------------------------------
    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def list_jobs(self, limit: int = 40) -> List[Dict[str, Any]]:
        with self._lock:
            jobs = list(self._jobs.values())
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return [j.to_dict() for j in jobs[:limit]]

    def list_state_jobs(self, limit: int = 20) -> List[Dict[str, Any]]:
        """
        给 /api/state 用的**轻量**任务列表：不带日志、只留界面需要的字段。
        （完整日志走 /api/jobs 或单独的日志接口，避免每秒 400KB 轮询）
        """
        with self._lock:
            items = list(self._jobs.values())
        items.sort(key=lambda j: j.created_at, reverse=True)
        out = []
        for j in items[:limit]:
            try:
                d = j.to_dict(with_logs=False)
            except Exception:
                continue
            # ★ 2026-11-04：保留**最近 15 行日志**（选品车日志面板要用），
            #   但把整份日志去掉，避免每秒几百 KB。
            # 直接从 job 里取最后 15 行（不再整份 to_dict，任务日志多时很慢）
            try:
                _all = list(getattr(j, "logs", []) or [])[-15:]
            except Exception:
                _all = []
            d["logs"] = _all
            d["log"] = _all[-1] if _all else ""
            out.append(d)
        return out

    def clear_finished(self) -> int:
        """清掉已经结束的任务记录。"""
        with self._lock:
            finished = [jid for jid, j in self._jobs.items() if j.status in ("success", "failed", "stopped")]
            for jid in finished:
                self._jobs.pop(jid, None)
        return len(finished)

    def running_jobs(self) -> List[Job]:
        with self._lock:
            return [j for j in self._jobs.values() if j.status in ("pending", "running")]

    @staticmethod
    def _first_file_path(files: Any) -> str:
        """
        从任务结果的 files 里取出**第一个真实路径**。

        ⚠ 这里踩过坑：百应任务的 files **不是路径列表，而是字典列表**
        （每项长这样 {"name":..., "path":..., "rel_path":..., "size":...}）。
        之前直接 files[0] 当路径用，会报
        "expected str, bytes or os.PathLike object, not dict"，
        一键成片到这一步就断了。
        """
        for f in (files or []):
            if isinstance(f, dict):
                p = f.get("path") or f.get("rel_path") or f.get("name") or ""
            else:
                p = str(f or "")
            if p:
                return p
        return ""

    @staticmethod
    def _job_ref(res: Any) -> str:
        """
        从 start_* 的返回值里取任务 id。

        统一成一个函数的原因：start_* 返回的是 job.to_dict()（字段叫 "id"），
        但接口层对外又习惯叫 "job_id" —— 两种写法各写各的就会像
        _pipeline_core 那样写错一个 key 直接 KeyError，整个功能用不了。
        """
        if not isinstance(res, dict):
            return ""
        return str(res.get("id") or res.get("job_id") or "")

    def _browser_slot(self, job=None):
        """
        并发闸的**上下文管理器**写法：

        async with self._browser_slot(job):
                ...干活...

        为什么做成上下文管理器：直接 await acquire/release 要手动 try/finally，
        而我们的函数体很长，靠脚本包一层很容易把缩进弄错（我已经弄错过一次，
        结果同一个类里出现了两个同名方法，带闸的那个被静默覆盖）。
        用 async with 只需要在函数体外面套一层、整块缩进 4 格，机械且可验证。
        """
        return _BrowserSlot(self, job)

    def _browser_gate(self):
        """
        "要开浏览器访问站点"的任务共用的一道闸。

        ⚠ 为什么需要：用户开 3 组一键成片，就是 3 个浏览器**同时**猛打百应，
        很容易被限流 → 表现就是"老是网络错误"。
        以前只有发布那一步有限流（MAX_PARALLEL），百应/豆包完全没有。

        用 asyncio.Semaphore，但要注意：它必须绑在**同一个事件循环**上，
        而我们的任务都跑在 RUNNER 那个全局循环里，所以可以懒加载缓存。
        """
        import asyncio as _a

        loop = None
        try:
            loop = _a.get_running_loop()
        except RuntimeError:
            return None
        gate = getattr(self, "_gate", None)
        if gate is None or getattr(self, "_gate_loop", None) is not loop:
            n = max(1, int(getattr(config, "BROWSER_MAX_CONCURRENT", 2)))
            gate = _a.Semaphore(n)
            self._gate = gate
            self._gate_loop = loop
        return gate

    async def _stagger(self, job) -> None:
        """错开启动：每个任务开始前随机等一会儿，别让所有窗口同时打过去。"""
        import random

        span = float(getattr(config, "PIPELINE_STAGGER", 0.0))
        if span <= 0:
            return
        wait = random.uniform(0, span)
        if wait > 1.0:
            job.log("错开启动：先等 %.1f 秒，避免多个窗口同时请求被限流" % wait)
            await asyncio.sleep(wait)

    @staticmethod
    def _is_real_login_error(text: str) -> bool:
        """
        这个错误**真的是登录失效**吗？

        用户反馈：控制台对某些账号的「登录失效」提示不准。
        查下来是：**任何异常**（网络慢、浏览器起不来、页面超时）
        都会被写成 status=need_login，于是明明登录着也被标成已失效。
        """
        t = str(text or "")
        strong = ("LoginExpired", "还没登录", "登录已失效", "登录过期",
                  "未登录", "请重新登录", "扫码登录", "登录状态已失效")
        return any(k in t for k in strong)

    def _mark_need_login_if_real(self, account_id: str, text: str,
                                 reason: str = "") -> bool:
        """真的是登录问题才标 need_login；否则保持原状态（只记日志）。"""
        if self._is_real_login_error(text):
            try:
                store.update_account(account_id, status="need_login",
                                     login_expired_reason=(reason or str(text))[:120],
                                     login_expired_at=time.time())
            except Exception:
                pass
            return True
        return False

    def _new_job(self, **kwargs) -> Job:

        # ★ 新任务一律先解除「已停止」硬闸（否则开不了浏览器窗口）
        try:
            self.browsers.unblock()
        except Exception:
            pass
        job = Job(**kwargs)
        with self._lock:
            self._jobs[job.id] = job
        # ★ 有任务开始了 -> 解除"禁止开新窗口"的闸（强制停止时上的）
        try:
            self.browsers.block_new_windows(False)
        except Exception:
            pass
        return job

    # ------------------------------------------------------------------
    # 停
    # ------------------------------------------------------------------
    async def _finally_close_window(self, job: "Job") -> None:
        """
        检测 / 登录类任务结束后关掉该账号窗口（用户要求：检测完关窗、
        登录成功也别把窗口留着）。

           · check  ：一定关（检测完就不需要窗口了）
           · login  ：成功/失败都关（失败时也关，避免一堆残留窗口）
           · open   ：不关（用户要看）
        """
        try:
            kind = str(getattr(job, "kind", "") or "")
            if kind not in ("check", "login"):
                return
            acc = str(getattr(job, "account_id", "") or "")
            if not acc:
                return
            try:
                await asyncio.wait_for(
                    self.browsers.close_context(acc, force=True), timeout=20)
                job.log("  已关闭该账号窗口")
            except Exception as exc:
                job.log("  （关窗口失败：%s）" % str(exc)[:40])
        except Exception:
            pass

    def _spawn_job(self, job: "Job", coro) -> None:
        """
        提交任务协程，并保证「被取消/异常」时把 job 状态落下来
        （否则界面会一直显示"运行中"，点了停止也没变化）。
        """
        import asyncio as _a

        async def _wrapper():
            try:
                await coro
            except _a.CancelledError:
                job.set(status="stopped", message="已停止", finished_at=time.time())
                raise
            except Exception as exc:  # 任务自己的异常由原逻辑处理过，这里兜底
                if job.status in ("pending", "running"):
                    job.set(status="failed", message=str(exc)[:200],
                            finished_at=time.time())
                raise
            finally:
                # ★ 检测 / 登录结束 → 关窗口
                try:
                    await self._finally_close_window(job)
                except Exception:
                    pass

        self.runner.submit_task(_wrapper(), job.id)

    def stop(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None or job.status in ("success", "failed", "stopped"):
            return False
        job.cancel.set()
        job.log("收到停止指令，正在中断…")
        # ★ 2026-11-04：光置标志不够 —— 任务可能卡在 Playwright await 里看不到它，
        #   这里直接把协程任务 cancel 掉（CancelledError 不会被 except Exception 吞）。
        try:
            _n = self.runner.cancel_key(job.id)
            if _n:
                job.log("已强制中断正在等待的页面操作（%d 个）" % _n)
        except Exception as exc:
            job.log("（取消任务时出错：%s）" % str(exc)[:50])
        self.runner.submit(self._force_close_later(job))
        return True

    def stop_all(self) -> int:
        count = 0
        for job in self.running_jobs():
            if self.stop(job.id):
                count += 1
        return count

    async def _force_close_later(self, job: Job) -> None:
        """给正常中断 4 秒，还卡着就再取消一次 + 直接关窗口 + 标 stopped。"""
        await asyncio.sleep(4)
        if job.status in ("pending", "running"):
            job.log("任务仍无响应，强制中断并关闭该账号的浏览器窗口")
            try:
                self.runner.cancel_key(job.id)
            except Exception:
                pass
            try:
                await self.browsers.close_context(job.account_id, force=True)
            except Exception:
                try:
                    await self.browsers.close_context(job.account_id)
                except Exception:
                    pass
            # 关窗后任务通常已经死了；再把状态落定，避免界面一直显示运行中
            await asyncio.sleep(1.5)
            if job.status in ("pending", "running"):
                job.set(status="stopped", message="已停止（强制关闭窗口）",
                        finished_at=time.time())

    # ------------------------------------------------------------------
    # 新增账号（扫码登录）
    # ------------------------------------------------------------------
    def start_login(self, note: str = "", kind: str = config.ROLE_PUBLISH) -> Dict[str, Any]:
        kind = kind if kind in config.ROLES else config.ROLE_PUBLISH
        account = store.add_account(
            nickname="", status="logging_in", note=note, roles=[kind]
        )
        label = {
            config.ROLE_BUYIN: "百应账号",
            config.ROLE_DOUBAO: "豆包账号",
            config.ROLE_DOUYIN: "抖音账号",
            getattr(config, "ROLE_QC", "qianchuan"): "小千川号",
            getattr(config, "ROLE_QC_BIG", "qc_big"): "大千川号",
        }.get(kind, "发布账号")
        job = self._new_job(kind="login", account_id=account["id"], nickname="新" + label)
        job.login_kind = kind
        job.set(status="running", progress=5)
        # ★ 一开始就把"要打开哪个站"写清楚（排错一眼可见）
        try:
            _u = config.role_home_url(kind)
            if kind == config.ROLE_BUYIN:
                _u = (getattr(config, "BUYIN_LOGIN_URL_FORCE", "") or _u)
            job.log("准备登录%s：%s" % (label, _u[:90]))
        except Exception:
            pass
        job.log("已创建%s槽位 %s，正在打开独立浏览器窗口…" % (label, account["id"]))
        self.runner.submit_task(self._run_login(job, account, kind), job.id)
        return {"job": job.to_dict(), "account": account, "kind": kind}

    def start_stats(self, account_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        """抓数据报表：对每个发布号去创作者中心数据中心取一次概览。"""
        ids = [a for a in (account_ids or []) if a]
        if not ids:
            ids = [a["id"] for a in store.list_accounts() if a.get("is_publish")]
        if not ids:
            return {"ok": False, "error": "没有可用的发布号"}
        job = self._new_job(kind="stats", nickname="数据报表")
        job.set(status="running", progress=3, message="正在抓 %d 个账号的数据…" % len(ids))
        self.runner.submit_task(self._run_stats(job, ids), job.id)
        return {"ok": True, "job": job.to_dict(), "count": len(ids)}

    async def _run_stats(self, job: Job, account_ids: List[str]) -> None:
        from core import stats

        got, failed = [], []
        try:
            for i, aid in enumerate(account_ids, 1):
                if job.cancel.is_set():
                    raise Stopped()
                acc = store.get_account(aid)
                if acc is None:
                    continue
                job.set(progress=5 + int(i / max(1, len(account_ids)) * 85),
                        message="抓第 %d/%d 个：%s" % (i, len(account_ids),
                                                      acc.get("display_name")))
                page = None
                try:
                    ctx, page = await self.browsers.open_context(aid)
                    client = DouyinClient(page, ctx, job.log, account_id=aid)
                    one = await stats.collect_account(client, acc, cancel=job.cancel)
                    if one.get("ok"):
                        one["at"] = time.time()
                        stats.save_snapshot(one)
                        got.append(one)
                        job.log("  ✅ %s：%s" % (acc.get("display_name"),
                                               "、".join("%s %s" % (k, v.get("text"))
                                                         for k, v in (one.get("metrics") or {}).items())))
                    else:
                        failed.append(acc.get("display_name"))
                        job.log("  ⚠ %s：%s" % (acc.get("display_name"), one.get("error")))
                        await self._shoot(page, job)
                except Exception as exc:
                    failed.append(acc.get("display_name"))
                    job.log("  ⚠ %s 抓取失败：%s" % (acc.get("display_name"), exc))
                finally:
                    try:
                        await self.browsers.close_context(aid)
                    except Exception:
                        pass

            rep = stats.report()
            job.result = rep
            job.set(status="success" if got else "failed", progress=100,
                    message="抓到 %d 个账号的数据%s"
                            % (len(got), ("，%d 个失败" % len(failed)) if failed else ""))
            if failed:
                job.log("⚠ 失败：%s（多为登录失效或页面改版，可点「导出诊断包」发我）"
                        % "、".join(str(x) for x in failed))
        except Stopped:
            job.set(status="stopped", message="已停止")
        except Exception as exc:
            job.set(status="failed", message="抓数据失败：%s" % exc)
        finally:
            job.finished_at = time.time()

    def start_login_role(self, account_id: str, role: str) -> Optional[Dict[str, Any]]:
        """
        给**已有账号**登录某个服务（＋百应 / ＋豆包 / ＋发布）。

        为什么需要：以前点「＋百应」只是给账号贴了个角色标签，其实那个号
        根本没登录过百应 —— 一打开就是未登录状态（用户反馈过）。
        现在改成：贴标签的同时**真的去走一遍登录流程**，
        用的是这个账号已有的浏览器资料，登录成功才把角色留下。
        """
        account = store.get_account(account_id)
        if account is None:
            return None
        role = role if role in config.ROLES else config.ROLE_PUBLISH
        job = self._new_job(kind="login", account_id=account_id,
                            nickname=account.get("display_name") or "")
        job.login_kind = role
        job.prefer_role = role
        job.set(status="running", progress=5)
        job.log("准备给「%s」登录%s（用同一个浏览器资料，不用重新加账号）"
                % (account.get("display_name"), config.ROLE_LABELS.get(role, role)))
        self.runner.submit_task(self._run_login_existing(job, account, role), job.id)
        return job.to_dict()

    async def _run_login_existing(self, job: Job, account: Dict[str, Any], role: str) -> None:
        """在已有账号上补登录某个角色，成功后把角色并进去。"""
        account_id = account["id"]
        page = None
        try:
            ctx, page = await self.browsers.open_context(account_id)
            await self._front_page(page, job)
            job.set(progress=10)

            if role == config.ROLE_BUYIN:
                from core.buyin import BuyinCancelled, BuyinClient, BuyinError

                client = BuyinClient(page, ctx, job.log, account_id=account_id)
                job.log("正在打开抖音电商百应…")
                await client.ensure_login(config.LOGIN_TIMEOUT, cancel=job.cancel)
                info = await client.capture_profile(download_avatar=True)
            elif role == config.ROLE_DOUBAO:
                from core.doubao_web import (DoubaoCancelled, DoubaoError,
                             DoubaoQuotaExceeded, DoubaoWebClient)

                client = DoubaoWebClient(page, ctx, job.log, account_id=account_id,
                                 browsers=self.browsers)
                job.log("正在打开豆包网页版…")
                await client.ensure_login(
                    getattr(config, "DOUBAO_LOGIN_TIMEOUT", config.LOGIN_TIMEOUT), cancel=job.cancel)
                info = await client.capture_profile(download_avatar=True)
            elif role == getattr(config, "ROLE_QC", "qianchuan"):
                # ★ 需求2：千川号（https://qianchuan.jinritemai.com/）
                from core import qianchuan as _qc

                client = _qc.QianchuanClient(page, ctx, job.log,
                                             account_id=account_id)
                job.log("正在打开巨量千川…（请点登录页底部的抖音按钮扫码）")
                await client.ensure_login(cancel=job.cancel, interactive=True)
                info = {"nickname": account.get("display_name")
                        or account.get("nickname") or "千川号"}
            elif role == config.ROLE_DOUYIN:
                from core.douyin_web import (DouyinWebCancelled, DouyinWebClient,
                                             DouyinWebError)
                
                client = DouyinWebClient(page, ctx, job.log, account_id=account_id)
                job.log("正在打开抖音网页版（www.douyin.com）…")
                await client.ensure_login(
                    getattr(config, "DOUYIN_WEB_LOGIN_TIMEOUT", config.LOGIN_TIMEOUT),
                    cancel=job.cancel)
                info = await client.capture_profile(download_avatar=True)
                if info.get("douyin_id"):
                    job.log("抖音号：%s" % info["douyin_id"])
            else:
                client = DouyinClient(page, ctx, job.log, account_id=account_id)
                st = await client.status()
                if st["logged_in"]:
                    info = {"nickname": st.get("nickname") or account.get("nickname") or ""}
                else:
                    job.log("请在窗口里用抖音 App 扫码登录创作者中心（最长等 %d 秒）"
                            % config.LOGIN_TIMEOUT)
                    nick = await client.wait_for_login(config.LOGIN_TIMEOUT, cancel=job.cancel)
                    try:
                        _pi = await client.capture_profile(download_avatar=True) or {}
                    except Exception:
                        _pi = {}
                    self._adopt_avatar(account_id)
                    info = {"nickname": nick or (_pi.get("nickname") or "")}

            roles = sorted(set(account.get("roles") or []) | {role})
            try:
                self._adopt_avatar(account_id)
            except Exception:
                pass
            store.update_account(account_id, roles=roles, status="ready", last_login_at=time.time())
            label = config.ROLE_LABELS.get(role, role)
            job.set(status="success", progress=100,
                    message="已给「%s」登录%s 成功，现在角色：%s"
                            % (account.get("display_name"), label,
                               " / ".join(config.ROLE_LABELS.get(r, r) for r in roles)))
            job.log("✅ 登录成功，已加上「%s」角色" % label)
        except Exception as exc:
            job.set(status="failed", message="登录失败：%s" % exc)
            job.log("登录失败：%s" % exc)
            await self._shoot(page, job)
        finally:
            job.finished_at = time.time()
            if config.KEEP_BROWSER_OPEN:
                pass
            elif job.status == "failed":
                job.log("窗口先给你留着，方便手动登录；登好后点卡片上的「检测」即可")
            else:
                try:
                    await self.browsers.close_context(account_id)
                except Exception:
                    pass

    async def _run_login(self, job: Job, account: Dict[str, Any], kind: str = config.ROLE_PUBLISH) -> None:
        if kind == config.ROLE_BUYIN:
            await self._run_login_buyin(job, account)
            return
        if kind == config.ROLE_DOUBAO:
            await self._run_login_doubao(job, account)
            return
        if kind == config.ROLE_DOUYIN:
            # ★ 抖音号：登录 www.douyin.com（不是创作者中心）
            await self._run_login_douyin_web(job, account)
            return
        if kind in (getattr(config, "ROLE_QC", "qianchuan"),
                    getattr(config, "ROLE_QC_BIG", "qc_big")):
            # ★ 千川号 / 大千川号：都登录 qianchuan.jinritemai.com（扫码）
            await self._run_login_qianchuan(job, account)
            return
        account_id = account["id"]
        ctx = None
        page = None
        try:
            ctx, page = await self.browsers.open_context(account_id)
            await self._front_page(page, job)
            job.set(progress=10)
            client = DouyinClient(page, ctx, job.log, account_id=account_id)

            st = await client.status()
            if st["logged_in"] and st.get("nickname"):
                nickname = st["nickname"]
                job.log("该浏览器窗口此前已登录：%s" % nickname)
            elif st["logged_in"]:
                job.log("已登录，尝试识别昵称…")
                nickname = await client.probe_nickname()
                if not nickname:
                    nickname = ""
            else:
                job.set(progress=15)
                job.log(
                    "请在弹出的浏览器窗口里用抖音 App 扫码登录（最长等待 %d 秒）"
                    % config.LOGIN_TIMEOUT
                )
                nickname = await client.wait_for_login(config.LOGIN_TIMEOUT, cancel=job.cancel)

            # 登录成功后把头像也抓下来（★ 2026-11-15：抓完要刷新 avatar_ts，
            #   否则账号库只显示昵称、不显示头像）
            try:
                await client.capture_profile(download_avatar=True)
            except Exception:
                pass
            self._adopt_avatar(account_id)

            # 昵称兜底：抓不到就用占位名，前端可以手动改名
            if not nickname:
                nickname = "抖音账号-" + account_id[-4:]
                job.log("昵称自动识别失败，先用占位名「%s」，可在账号卡片上点「改名」修正" % nickname)
            else:
                job.log("识别到昵称：%s" % nickname)

            # 同昵称合并（★ 2026-11-15 用户选方案 A：同名多平台合成一条多角色账号）
            self._adopt_avatar(account_id)
            dup = None
            if store.nickname_is_real(nickname):
                _merged = await self._merge_same_nickname(job, account_id,
                                                    nickname, config.ROLE_PUBLISH)
                if _merged:
                    job.set(nickname=nickname, status="success", progress=100,
                            message="发布号登录成功，已合并到同名账号：%s" % nickname)
                    return
            dup = None
            if dup and dup["id"] != account_id:
                # 同名 = 同一个抖音号。**必须把「发布号」角色补上去**，
                # 否则它可能只是个百应号/豆包号，合并完还是不能发布
                # （用户遇到过：扫码登录成功，但控制台说"不是发布号，不能发布"）。
                roles = sorted(set(dup.get("roles") or []) | {config.ROLE_PUBLISH})
                role_text = " / ".join(config.ROLE_LABELS.get(r, r) for r in roles)
                job.log("账号库里已经存在同名账号（%s），合并登录态并补上「发布号」角色" % nickname)
                job.log("该账号现在的角色：%s" % role_text)
                try:
                    await self.browsers.close_context(account_id)
                except Exception:
                    pass
                store.merge_profiles(dup["id"], account_id)
                store.update_account(
                    dup["id"], nickname=nickname, roles=roles,
                    status="ready", last_login_at=time.time()
                )
                store.update_account(account_id, status="need_login",
                                     login_expired_at=time.time(),
                                     login_expired_reason="登录未完成（记录已保留）")
                job.account_id = dup["id"]
                job.set(
                    nickname=nickname,
                    status="success",
                    progress=100,
                    message="发布号登录成功，已合并到已有账号：%s（角色：%s）" % (nickname, role_text),
                )
            else:
                roles = sorted(set(account.get("roles") or []) | {config.ROLE_PUBLISH})
                store.update_account(
                    account_id, nickname=nickname, roles=roles,
                    status="ready", last_login_at=time.time()
                )
                job.set(
                    nickname=nickname,
                    status="success",
                    progress=100,
                    message="发布号登录成功：%s" % nickname,
                )
        except Stopped:
            job.set(status="stopped", message="已取消登录")
            job.log("登录已取消")
            store.update_account(account_id, status="need_login",
                                 login_expired_at=time.time(),
                                 login_expired_reason="登录未完成（记录已保留）")
        except Exception as exc:
            job.set(status="failed", message=str(exc))
            job.log("登录失败：%s" % exc)
            if not self._mark_need_login_if_real(account_id, exc, "抖音登录失败"):
                job.log("  ⚠ 这不是登录失效，只是这次没登上（网络/页面问题）")
            await self._shoot(page, job)
        finally:
            job.finished_at = time.time()
            # ★ 2026-11-05：登录结束就关窗（用户要求：登录成功也别把窗口留着）
            try:
                await asyncio.wait_for(
                    self.browsers.close_context(job.account_id, force=True),
                    timeout=20)
                job.log("  已关闭登录窗口")
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 新增「百应账号」：登录抖音电商百应（达人工作台）
    # ------------------------------------------------------------------

    # ---------------------------------------------------------------
    # 账号录入的公共逻辑（2026-11-15）
    # ---------------------------------------------------------------
    def _adopt_avatar(self, account_id: str) -> bool:
        """登录后如果本地已有头像文件，就刷新 avatar_ts（前端据此显示头像）。"""
        try:
            if store.avatar_path(account_id).is_file():
                store.update_account(account_id, avatar_ts=time.time())
                return True
        except Exception:
            pass
        return False

    async def _merge_same_nickname(self, job, account_id: str,
                             nickname: str, role: str) -> str:
        """同昵称（多平台同一个号）→ 合并成一条多角色账号（用户选方案 A）。

        安全规则：
          · 昵称必须是"真昵称"（不是占位名/豆包默认「用户+数字」），否则不合并
          · 合并资料目录失败就不删原记录，宁可不合并也不能丢登录态
          · 合并成功后把临时记录删掉，并把头像挪过去
        返回合并后的账号 id；没有合并返回 ""。
        """
        try:
            if not store.nickname_is_real(nickname):
                return ""
            dup = store.find_by_nickname(nickname, exclude_id=account_id)
            if not dup or str(dup.get("id") or "") == str(account_id):
                return ""
            dup_id = str(dup["id"])
            me = store.get_account(account_id) or {}
            roles = sorted(set(dup.get("roles") or [])
                           | set(me.get("roles") or []) | {role})
            job.log("账号库里已有同名账号「%s」，合并成一条多角色账号（角色：%s）"
                    % (nickname, " / ".join(config.ROLE_LABELS.get(r, r) for r in roles)))
            # 先把临时账号的浏览器关掉，再合并资料目录（否则文件被占用）
            try:
                await asyncio.wait_for(
                    self.browsers.close_context(account_id, force=True), timeout=20)
            except Exception:
                pass
            try:
                store.merge_profiles(dup_id, account_id)
            except Exception as exc:
                job.log("  （合并资料目录失败，先不合并，避免丢登录态：%s）" % str(exc)[:60])
                return ""
            # 头像跟着合并过去
            try:
                src_av = store.avatar_path(account_id)
                if src_av.is_file():
                    import shutil as _sh
                    dst_av = store.avatar_path(dup_id)
                    dst_av.parent.mkdir(parents=True, exist_ok=True)
                    _sh.copy2(str(src_av), str(dst_av))
            except Exception:
                pass
            fields = {"nickname": nickname, "roles": roles, "status": "ready",
                      "last_login_at": time.time()}
            if store.avatar_path(dup_id).is_file():
                fields["avatar_ts"] = time.time()
            store.update_account(dup_id, **fields)
            try:
                store.delete_account(account_id, remove_profile=False)
                job.log("  临时记录已合并删除（只保留一条账号）")
            except Exception as exc:
                job.log("  （删临时记录失败：%s）" % str(exc)[:50])
            try:
                job.account_id = dup_id
            except Exception:
                pass
            return dup_id
        except Exception as exc:
            try:
                job.log("  （同名合并失败，按新账号保留：%s）" % str(exc)[:60])
            except Exception:
                pass
            return ""

    def _cleanup_placeholder(self, job: Job, account_id: str) -> None:
        """★ 2026-11-05：登录没成功也保留账号记录（用户要求：添加了就要能看到）"""
        try:
            store.update_account(account_id, status="need_login",
                                 login_expired_at=time.time(),
                                 login_expired_reason="登录未完成（可重新检测或删除）")
            job.log("  账号记录已保留（状态：需要登录），可在卡片上重新检测或删除")
        except Exception:
            pass

    async def _run_login_buyin(self, job: Job, account: Dict[str, Any]) -> None:
        from core.buyin import BuyinCancelled, BuyinClient, BuyinError

        account_id = account["id"]
        page = None
        try:
            ctx, page = await self.browsers.open_context(account_id)
            await self._front_page(page, job)
            job.set(progress=10)
            client = BuyinClient(page, ctx, job.log, account_id=account_id)
            job.log("正在打开百应登录页…")
            # ★ 2026-11-04：直接用官方登录页（用户指定），停在这页等扫码
            try:
                _login_url = (getattr(config, "BUYIN_LOGIN_URL_FORCE", "")
                              or getattr(config, "BUYIN_LOGIN_URL", "")
                              or config.BUYIN_HOME)
                await page.goto(_login_url, wait_until="domcontentloaded",
                                timeout=60_000)
                await self._solo_page(page, job)
                job.log("  当前页面：%s" % str(page.url)[:90])
            except Exception as _ge:
                job.log("  打开百应登录页有点慢：%s" % str(_ge)[:60])

            # ★ 等用户扫码：最长等 LOGIN_TIMEOUT（600 秒），期间**不关窗口**
            await client.ensure_login(config.LOGIN_TIMEOUT, cancel=job.cancel)
            job.set(progress=65)

            job.log("✅ 扫码已完成（页面已离开登录页），继续读取账号资料…")
            # ★ ensure_login 成功 = 已经登录（它自己失败会抛异常）。
            #   这里只做"补充确认"，确认不到也**不判失败**（以前就是这里误杀账号）。
            try:
                _ok = bool(await client.is_logged_in())
            except Exception as _ie:
                _ok = True
                job.log("  （补充确认不可用：%s，按已登录继续）" % str(_ie)[:40])
            if not _ok:
                job.log("  ⚠ 补充确认说没登录，但页面已离开登录页 —— 先按已登录继续")
                try:
                    cur_url = str(page.url or "")
                except Exception:
                    cur_url = ""
                job.log("     当前页面：%s" % cur_url[:80])

            info = await client.capture_profile(download_avatar=True)
            nickname = (info.get("nickname") or "").strip()
            if not nickname:
                # ★ 再试两次（页面刚登录完，DOM 可能还没渲染好）
                for _rt in range(2):
                    await asyncio.sleep(2.5)
                    try:
                        info = await client.capture_profile(download_avatar=True)
                        nickname = (info.get("nickname") or "").strip()
                    except Exception:
                        nickname = ""
                    if nickname:
                        job.log("第 %d 次重试读到昵称：%s" % (_rt + 2, nickname))
                        break
            if not nickname:
                # ★ 2026-11-05：已经登录成功（上面 is_logged_in 通过了），
                #   只是昵称没抓到 —— 保留账号，别删！用占位名，之后可改名/检测补录。
                nickname = "百应账号-" + account_id[-4:]
                job.log("⚠ 已登录但没读到昵称，先用占位名「%s」（可在卡片上点「改名」）"
                        % nickname)
            else:
                job.log("识别到昵称：%s" % nickname)

            # ★ 2026-11-15：恢复同名合并（方案 A），安全规则见 _merge_same_nickname
            self._adopt_avatar(account_id)
            dup = None
            if store.nickname_is_real(nickname):
                _merged = await self._merge_same_nickname(job, account_id,
                                                    nickname, config.ROLE_BUYIN)
                if _merged:
                    job.set(nickname=nickname, status="success", progress=100,
                            message="百应登录成功，已合并到同名账号：%s" % nickname)
                    return
            if dup and dup["id"] != account_id:
                # 同一个抖音号：补上「百应号」角色，并保留刚登录的新资料
                roles = sorted(set(dup.get("roles") or []) | {config.ROLE_BUYIN})
                job.log("账号库里已有同名账号（%s），给它加上「百应号」角色" % nickname)
                try:
                    await self.browsers.close_context(account_id)
                except Exception:
                    pass
                store.merge_profiles(dup["id"], account_id)
                store.update_account(
                    dup["id"], nickname=nickname, roles=roles,
                    status="ready", last_login_at=time.time(),
                )
                store.update_account(account_id, status="need_login",
                                     login_expired_at=time.time(),
                                     login_expired_reason="登录未完成（记录已保留）")
                job.account_id = dup["id"]
                job.set(nickname=nickname, status="success", progress=100,
                        message="百应登录成功，已并入已有账号：%s" % nickname)
            else:
                store.update_account(
                    account_id, nickname=nickname,
                roles=sorted(set((store.get_account(account_id) or {}).get("roles") or [])
                             | {config.ROLE_BUYIN}),
                    status="ready", last_login_at=time.time(),
                )
                job.set(nickname=nickname, status="success", progress=100,
                        message="百应账号登录成功：%s" % nickname)
                job.log("✅ 已录入账号库：%s（%s）" % (nickname, account_id))
        except (BuyinCancelled, Stopped):
            job.set(status="stopped", message="已取消登录")
            job.log("百应登录已取消")
            store.update_account(account_id, status="need_login",
                                 login_expired_at=time.time(),
                                 login_expired_reason="登录未完成（记录已保留）")
        except BuyinError as exc:
            job.set(status="failed", message=str(exc))
            job.log("百应登录失败：%s" % exc)
            if not self._mark_need_login_if_real(account_id, exc, "百应登录失败"):
                job.log("  ⚠ 这不是登录失效，只是这次没登上（网络/页面问题）")
            # ★ 没登上就不该在账号库留一个"未知账号"
            try:
                _a = store.get_account(account_id) or {}
                if not (_a.get("nickname") or "").strip():
                    store.update_account(account_id, status="need_login",
                                         login_expired_at=time.time(),
                                         login_expired_reason="登录未完成（记录已保留）")
                    job.log("  已清理未完成的占位账号（没登录成功）")
            except Exception as _e:
                job.log("  （清理占位账号失败：%s）" % str(_e)[:40])
            await self._shoot(page, job)
        except Exception as exc:
            job.set(status="failed", message=str(exc))
            job.log("百应登录出错：%s" % exc)
            if not self._mark_need_login_if_real(account_id, exc, "百应登录出错"):
                job.log("  ⚠ 这不是登录失效")
            await self._shoot(page, job)
        finally:
            try:
                await asyncio.wait_for(
                    self.browsers.close_context(account_id, force=True), timeout=20)
                job.log("  已关闭登录窗口")
            except Exception:
                pass
            job.finished_at = time.time()
            if config.KEEP_BROWSER_OPEN:
                pass
            elif job.status == "failed":
                # 登录失败就别急着关窗：让用户能自己看页面、手动完成登录
                job.log("窗口先给你留着，方便自己手动登录；登好后点卡片上的「检测」即可")
            else:
                try:
                    await self.browsers.close_context(job.account_id)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # 检测账号（登录态 + 刷新昵称）。发布号看创作者中心，百应号看百应。
    # ------------------------------------------------------------------
    def start_check(self, account_id: str, role: str = "") -> Optional[Dict[str, Any]]:
        account = store.get_account(account_id)
        if account is None:
            return None
        job = self._new_job(kind="check", account_id=account_id, nickname=account.get("nickname", ""))
        job.set(status="running", progress=10)
        job.prefer_role = role
        job.log("开始检测账号：%s（%s）" % (account.get("display_name"), account.get("role_text", "")))
        try:
            _roles = account.get("roles") or []
            _pick = role if (role and role in _roles) else (
                'publish' if 'publish' in _roles else (_roles[0] if _roles else 'publish'))
            job.log("将要检测的角色：%s" % config.ROLE_LABELS.get(_pick, _pick))
        except Exception:
            pass
        self.runner.submit_task(self._run_check(job, account), job.id)
        return job.to_dict()

    async def _run_check_qianchuan(self, job: Job,
                                   account: Dict[str, Any]) -> None:
        """千川号检测：打开巨量千川，看是不是登录状态。"""
        from core import qianchuan as _qc

        account_id = account["id"]
        try:
            ctx, page = await self.browsers.open_context(account_id)
            await self._front_page(page, job)
            job.set(progress=20)
            client = _qc.QianchuanClient(page, ctx, job.log,
                                         account_id=account_id)
            job.log("正在打开巨量千川检查登录态…")
            try:
                await page.goto(config.QC_HOME, wait_until="domcontentloaded",
                                timeout=60_000)
            except Exception as exc:
                job.log("打开千川有点慢：%s" % str(exc)[:70])
            import asyncio as _a
            ok = False
            try:
                ok = bool(await client.is_logged_in())
            except Exception:
                ok = False
            for _ in range(4):
                if ok:
                    break
                await _a.sleep(1.2)
                try:
                    ok = bool(await client.is_logged_in())
                except Exception:
                    ok = False
            if ok:
                job.log("✅ 千川号是登录状态")
                job.set(status="success", progress=100,
                        message="千川已登录")
                try:
                    store.update_account(account_id, status="logged_in",
                                         status_text="已登录")
                except Exception:
                    pass
            else:
                job.log("❌ 千川没登录（打开的是登录页）")
                job.set(status="failed", message="千川未登录，请重新扫码")
                try:
                    store.update_account(account_id, status="need_login",
                                         status_text="需要重新登录")
                except Exception:
                    pass
        except Exception as exc:
            job.log("检测千川出错：%s" % str(exc)[:110])
            job.set(status="failed", message=str(exc)[:100])
        finally:
            # ★ 检测完把窗口关掉（不留孤儿）
            try:
                await self.browsers.close_context(account_id)
            except Exception:
                pass

    async def _run_check_douyin(self, job: Job,
                                account: Dict[str, Any]) -> None:
        """
        检测「抖音号」登录态 —— 打开的是 **抖音网页版**（www.douyin.com），
        不是创作者中心（用户反馈：抖音号分类点检测跳到了创作者中心）。
        """
        from core.douyin_web import DouyinWebCancelled, DouyinWebClient

        account_id = account["id"]
        page = None
        try:
            ctx, page = await self.browsers.open_context(account_id)
            await self._front_page(page, job)
            client = DouyinWebClient(page, ctx, job.log, account_id=account_id)
            job.set(progress=25)
            job.log("正在打开抖音网页版（www.douyin.com）…")
            await page.goto(config.ROLE_HOME_URLS.get(config.ROLE_DOUYIN)
                            or "https://www.douyin.com/user/self",
                            wait_until="domcontentloaded", timeout=60_000)
            await asyncio.sleep(2.0)
            job.set(progress=60)
            try:
                _ok = bool(await client._is_logged_in())
            except Exception:
                _ok = False
            if _ok:
                nickname = account.get("nickname") or ""
                store.update_account(account_id, nickname=nickname,
                                     status="ready",
                                     last_login_at=time.time())
                job.set(nickname=nickname, status="success", progress=100,
                        message="登录有效：%s" % (nickname or "抖音号"))
                job.log("检测完成：抖音网页版登录有效")
            else:
                await asyncio.sleep(2.0)
                try:
                    _ok2 = bool(await client._is_logged_in())
                except Exception:
                    _ok2 = False
                if _ok2:
                    store.update_account(account_id, status="ready",
                                         last_login_at=time.time())
                    job.set(status="success", progress=100,
                            message="登录有效（复核后确认）")
                    job.log("检测完成：复核后确认登录有效")
                else:
                    store.update_account(account_id, status="need_login")
                    job.set(status="failed", progress=100,
                            message="登录已失效，请重新扫码")
                    job.log("检测结果：抖音网页版未登录")
        except DouyinWebCancelled:
            raise
        except Exception as exc:
            job.log("检测出错：%s" % str(exc)[:100])
            job.set(status="failed", progress=100, message=str(exc)[:120])
        finally:
            if page is not None:
                try:
                    await self.browsers.close_context(account_id)
                except Exception:
                    pass

    async def _run_check(self, job: Job, account: Dict[str, Any]) -> None:
        """
        检测登录态 —— **按角色去各自的站点查**，不是一律查抖音创作者中心。

          发布号 -> 抖音创作者中心
          百应号 -> 抖音电商百应
          豆包号 -> 豆包网页版
        同时有多个角色时按 发布 > 百应 > 豆包 取第一个。
        """
        # **按当前分类（优先角色）决定查哪里** —— 一个号可能同时是发布/百应/豆包，
        # 不能一律走第一个分支（用户反馈过：三种账号点检测都打开创作者中心）。
        prefer = (getattr(job, "prefer_role", "") or "").strip()
        roles = account.get("roles") or []
        if prefer and prefer in roles:
            target = prefer
        else:
            # ★ 需求5：以前这里**漏了 ROLE_DOUYIN**，
            #   所以「抖音号」分类点检测会退回 ROLE_PUBLISH -> 打开创作者中心。
            #   现在把抖音号也列进来（抖音号优先，因为它就是要查抖音网页版）。
            # ★ 2026-11-04：发布优先（以前把抖音号排在发布号前面，
            #   结果发布号点检测会去开抖音网页版，用户反馈"窗口对不上"）
            _order = (config.ROLE_PUBLISH,
                      getattr(config, "ROLE_QC", "qianchuan"),
                      config.ROLE_BUYIN, config.ROLE_DOUBAO,
                      config.ROLE_DOUYIN)
            target = next((r for r in _order if r in roles), config.ROLE_PUBLISH)
        job.log("按「%s」去检测" % config.ROLE_LABELS.get(target, target))
        _t_check = time.time()

        # ★ 2026-11-05：检测结束后**强制关掉该账号窗口**（用户要求：检测完关窗）
        async def _check_all() -> None:
            if target == config.ROLE_DOUYIN:
                await self._run_check_douyin(job, account)
                return
            if target == config.ROLE_BUYIN:
                await self._run_check_buyin(job, account)
                return
            if target == config.ROLE_DOUBAO:
                await self._run_check_doubao(job, account)
                return
            if target == getattr(config, "ROLE_QC", "qianchuan"):
                await self._run_check_qianchuan(job, account)
                return
            await self._check_publish(job, account)

        try:
            await _check_all()
        finally:
            try:
                await asyncio.wait_for(
                    self.browsers.close_context(account["id"], force=True),
                    timeout=20)
                job.log("  已关闭该账号窗口")
            except Exception as _ce:
                job.log("  （关窗口失败：%s）" % str(_ce)[:40])
        return

    async def _check_publish(self, job: Job, account: Dict[str, Any]) -> None:
        """发布号检测：抖音创作者中心（原来写在 _run_check 里的那段）。"""
        account_id = account["id"]
        page = None
        try:
            ctx, page = await self.browsers.open_context(account_id)
            await self._front_page(page, job)
            client = DouyinClient(page, ctx, job.log, account_id=account_id)
            job.log("正在访问抖音创作者中心…")
            st = await client.status()
            # ★ 检测完把这一页切到前台，并记录网址（避免看到旁边旧标签）
            await self._front_page(page, job)
            try:
                job.log("  当前页面：%s" % str(page.url)[:80])
            except Exception:
                pass
            job.set(progress=80)
            if st["logged_in"]:
                nickname = st.get("nickname") or account.get("nickname") or ""
                if st.get("avatar_url") and not store.avatar_path(account_id).is_file():
                    if await client.download_avatar(st["avatar_url"], account_id):
                        job.log("已捕获账号头像")
                store.update_account(
                    account_id,
                    nickname=nickname or account.get("nickname", ""),
                    status="ready",
                    last_login_at=time.time(),
                )
                job.set(nickname=nickname, status="success", progress=100, message="登录有效：%s" % nickname)
                job.log("检测完成，登录有效，昵称：%s（耗时 %.1f 秒）"
                        % (nickname, time.time() - locals().get('_t_check', time.time())))
            else:
                # ★ 用户反馈「登录失效提示不准」：读不到昵称不一定是真失效
                #   （页面还没渲染完 / 网络慢都会读不到）。再等 2 秒复核一次。
                await asyncio.sleep(2.0)
                again = await client.probe_nickname()
                if again:
                    store.update_account(account_id, nickname=again,
                                         status="ready",
                                         last_login_at=time.time())
                    job.set(nickname=again, status="success", progress=100,
                            message="登录有效（复核后确认）：%s" % again)
                    job.log("检测完成：复核后确认登录有效，昵称：%s" % again)
                else:
                    store.update_account(
                        account_id, status="need_login",
                        login_expired_reason="检测时读不到昵称（复核仍失败）",
                        login_expired_at=time.time())
                    job.set(status="failed", progress=100,
                            message="登录已失效，需要重新登录")
                    job.log("检测完成：复核后仍读不到昵称，判为登录失效")
        except Exception as exc:
            job.set(status="failed", message=str(exc))
            job.log("检测出错：%s" % exc)
            await self._shoot(page, job)
        finally:
            job.finished_at = time.time()
            if not config.KEEP_BROWSER_OPEN:
                try:
                    await self.browsers.close_context(account_id)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # 新增「豆包账号」：登录豆包网页版
    # ------------------------------------------------------------------
    async def _run_login_qianchuan(self, job: Job,
                                   account: Dict[str, Any]) -> None:
        """千川号登录：打开巨量千川，点登录页底部的抖音按钮扫码。"""
        from core import qianchuan as _qc

        account_id = account["id"]
        ctx = None
        _qc_ok = False
        try:
            ctx, page = await self.browsers.open_context(account_id)
            await self._front_page(page, job)
            job.set(progress=10)
            client = _qc.QianchuanClient(page, ctx, job.log,
                                         account_id=account_id)
            job.log("正在打开巨量千川…")
            await client.ensure_login(cancel=job.cancel, interactive=True)
            if not await client.is_logged_in():
                raise _qc.QCLoginExpired("千川还没登录")
            # ★ 用户反馈：头像和昵称识别不到 —— 现在真的去页面上读
            info = {}
            try:
                info = await client.capture_profile()
            except Exception as exc:
                job.log("  （读千川账号信息失败：%s）" % str(exc)[:60])
            name = (info.get("nickname") or account.get("display_name")
                    or account.get("nickname") or "千川号")
            # ★ 2026-11-09：状态统一成 ready（以前写 logged_in，账号库不认）
            fields = {"nickname": name, "status": "ready",
                      "last_login_at": time.time()}
            if info.get("advertiser_id"):
                fields["advertiser_id"] = info["advertiser_id"]
            try:
                store.update_account(account_id, **fields)
            except Exception:
                pass
            if info.get("avatar"):
                try:
                    store.update_account(account_id, avatar=info["avatar"])
                except Exception:
                    pass
            self._adopt_avatar(account_id)
            if store.nickname_is_real(name):
                _merged = await self._merge_same_nickname(job, account_id, name,
                                                    getattr(config, "ROLE_QC", "qianchuan"))
                if _merged:
                    job.log("  已合并到同名账号：%s" % name)
            job.log("✅ 千川号已登录：%s" % name)
            job.set(status="success", progress=100, message="千川号登录成功")
            _qc_ok = True
        except _qc.QCLoginExpired as exc:
            job.log("❌ %s" % str(exc)[:100])
            job.set(status="failed", message="千川没登录成功，请重试")
        except Exception as exc:
            job.log("❌ 千川登录出错：%s" % str(exc)[:120])
            job.set(status="failed", message=str(exc)[:100])
        finally:
            try:
                await asyncio.wait_for(
                    self.browsers.close_context(account_id, force=True), timeout=20)
                job.log("  已关闭登录窗口")
            except Exception:
                pass
            # ★ 2026-11-15：以前这里无条件执行，会把**已经登录成功**的千川号
            #   又改回「需要登录」（用户反馈的核心问题）。现在只在失败时才标记。
            if not _qc_ok:
                self._cleanup_placeholder(job, account_id)
            # ★ 登录结束把窗口关掉（别留孤儿进程）
            try:
                await self.browsers.close_context(account_id)
            except Exception:
                pass

    async def _run_login_douyin_web(self, job: Job,
                                    account: Dict[str, Any]) -> None:
        """
        抖音号登录：打开 www.douyin.com/user/self 扫码，
        抓昵称 / 头像 / 抖音号 存进账号。

        和「发布号」的区别：发布号登的是 creator.douyin.com（创作者中心），
        这个登的是 www.douyin.com（抖音网页版），用来搜别人、看别人作品。
        """
        from core.douyin_web import (DouyinWebCancelled, DouyinWebClient,
                                     DouyinWebError)

        account_id = account["id"]
        ctx, page = await self.browsers.open_context(account_id)
        await self._front_page(page, job)
        client = DouyinWebClient(page, ctx, job.log, account_id=account_id)
        job.log("正在打开抖音网页版（%s）…" % config.DOUYIN_WEB_SELF_URL)
        # ★ 先显式导航到 douyin.com —— 复用账号上下文时，浏览器可能还停在
        #   上一次的页面（比如创作者中心），用户会以为「打开的是创作者中心」。
        try:
            await page.goto(config.DOUYIN_WEB_SELF_URL,
                            wait_until="domcontentloaded", timeout=60_000)
            await asyncio.sleep(2.0)
        except Exception as exc:
            job.log("  导航到抖音网页版有点慢（继续）：%s" % str(exc)[:60])
        try:
            await client.ensure_login(cancel=job.cancel, interactive=True)
        except DouyinWebCancelled:
            job.set(status="stopped", message="已停止")
            return
        except LoginExpired as exc:
            self._handle_login_expired(job, account, exc)
            return

        info = await client.capture_profile(download_avatar=True)
        nickname = (info.get("nickname") or "").strip()
        dyid = (info.get("douyin_id") or "").strip()
        if nickname:
            job.log("识别到昵称：%s" % nickname)
        else:
            # ★ 2026-11-05：先确认是不是真的没登录；登录了只是昵称没读到就保留
            _logged = False
            try:
                _logged = bool(await client._is_logged_in())
            except Exception:
                _logged = False
            if not _logged:
                job.log("❌ 没读到昵称且确认未登录 → 判定失败并清理占位账号")
                job.set(status="failed", message="登录未完成（读不到账号信息）")
                self._cleanup_placeholder(job, account_id)
                return
            nickname = "抖音号-" + account_id[-4:]
            job.log("⚠ 已登录但没读到昵称，先用占位名「%s」（可改名）" % nickname)

        # ★ 2026-11-15：头像刷新 + 同名合并（方案 A）
        self._adopt_avatar(account_id)
        if store.nickname_is_real(nickname):
            _merged = await self._merge_same_nickname(job, account_id, nickname,
                                                config.ROLE_DOUYIN)
            if _merged:
                try:
                    if dyid:
                        store.update_account(_merged, douyin_id=dyid)
                except Exception:
                    pass
                job.set(nickname=nickname, status="success", progress=100,
                        message="抖音号登录成功，已合并到同名账号：%s" % nickname)
                return
        _cur = store.get_account(account_id) or {}
        _roles = sorted(set(_cur.get("roles") or []) | {config.ROLE_DOUYIN})
        extra = {"douyin_id": dyid} if dyid else {}
        # ★ 2026-11-09：以前这里漏了 status → 账号库一直显示「登录中」
        store.update_account(account_id, nickname=nickname, roles=_roles,
                             status="ready", last_login_at=time.time(), **extra)
        job.set(nickname=nickname, status="success", progress=100,
                message="抖音号登录成功：%s（抖音号 %s）"
                        % (nickname, dyid or "未识别"))
        job.log("抖音号登录成功：%s（抖音号 %s）" % (nickname, dyid or "未识别"))
        # 用完关掉窗口（自检要求：所有任务都不能把浏览器窗口留着）
        try:
            await self.browsers.close_context(account_id)
        except Exception:
            pass

    async def _run_login_doubao(self, job: Job, account: Dict[str, Any]) -> None:
        from core.doubao_web import (DoubaoCancelled, DoubaoError,
                             DoubaoQuotaExceeded, DoubaoWebClient)

        account_id = account["id"]
        page = None
        try:
            ctx, page = await self.browsers.open_context(account_id)
            await self._front_page(page, job)
            job.set(progress=10)
            client = DoubaoWebClient(page, ctx, job.log, account_id=account_id,
                                 browsers=self.browsers)
            job.log("正在打开豆包网页版…")
            # ★ 2026-11-04：先显式导航到豆包首页，避免复用窗口停在创作者中心
            try:
                await page.goto(config.DOUBAO_HOME, wait_until="domcontentloaded",
                                timeout=60_000)
                await self._solo_page(page, job)
            except Exception as _ge:
                job.log("  打开豆包首页有点慢：%s" % str(_ge)[:60])
            _dlg = getattr(config, "DOUBAO_LOGIN_TIMEOUT", config.LOGIN_TIMEOUT)
            try:
                await client.ensure_login(_dlg, cancel=job.cancel)
            except Exception as _de:
                _dm = str(_de)
                # ★ 2026-11-05：页面跳转被打断（ERR_ABORTED / detached）不算没登录，
                #   重新打开首页再等一次
                job.log("  等待登录时页面跳转被打断（%s），重试一次…" % _dm[:50])
                try:
                    await page.goto(config.DOUBAO_HOME, wait_until="domcontentloaded",
                                    timeout=60_000)
                except Exception:
                    pass
                await asyncio.sleep(2.0)
                await client.ensure_login(_dlg, cancel=job.cancel)
            await self._front_page(page, job)
            job.set(progress=65)

            info = await client.capture_profile(download_avatar=True)
            nickname = (info.get("nickname") or "").strip()
            if not nickname:
                for _rt in range(2):
                    await asyncio.sleep(2.5)
                    try:
                        info = await client.capture_profile(download_avatar=True)
                        nickname = (info.get("nickname") or "").strip()
                    except Exception:
                        nickname = ""
                    if nickname:
                        break
            if nickname:
                job.log("识别到昵称：%s" % nickname)
            else:
                # ★ 2026-11-15：抓不到昵称时**不要覆盖已有的真昵称**
                _old_nick = str((store.get_account(account_id) or {}).get("nickname") or "")
                if store.nickname_is_real(_old_nick):
                    nickname = _old_nick
                    job.log("这次没读到昵称，保留原来的「%s」" % nickname)
                else:
                    # 再等一次：豆包刚登录时昵称接口经常慢半拍
                    for _rt in range(3):
                        await asyncio.sleep(2.0)
                        try:
                            info = await client.capture_profile(download_avatar=True)
                            nickname = (info.get("nickname") or "").strip()
                        except Exception:
                            nickname = ""
                        if nickname:
                            job.log("再等 %d 次后读到昵称：%s" % (_rt + 1, nickname))
                            break
                    if not nickname:
                        nickname = "豆包账号-" + account_id[-4:]
                        job.log("昵称没抓到，先用占位名「%s」，可在卡片上点「改名」修正" % nickname)

            # ★ 关掉「同名就合并」！
            #
            #   用户反馈：昵称是「用户+一串数字」、没有头像的豆包号，
            #   添加后**刷新一下就消失了**。
            #   原因就是这个分支：豆包的默认昵称极容易撞名
            #   （抓不到真昵称时都是「用户12345678」这种），
            #   于是 find_by_nickname 匹配到别的号 -> merge_profiles ->
            #   delete_account(新号) -> 刷一下列表就没了。
            #
            #   所以这里**一律不按昵称合并**。
            #   真要合并请到「检查账号」里手动合并（那个会先列出来给你看）。
            # ★ 2026-11-15 用户选了方案 A：同昵称合并成一条多角色账号。
            #   但只在"真昵称"时合并（占位名/「用户12345678」不合并），
            #   避免重演历史上"添加后账号消失"的问题。
            self._adopt_avatar(account_id)
            dup = None
            if store.nickname_is_real(nickname):
                _merged = await self._merge_same_nickname(job, account_id,
                                                    nickname, config.ROLE_DOUBAO)
                if _merged:
                    job.set(nickname=nickname, status="success", progress=100,
                            message="豆包号登录成功，已合并到同名账号：%s" % nickname)
                    return
            if dup and dup["id"] != account_id:
                roles = sorted(set(dup.get("roles") or []) | {config.ROLE_DOUBAO})
                job.log("账号库里已有同名账号（%s），给它加上「豆包号」角色" % nickname)
                try:
                    await self.browsers.close_context(account_id)
                except Exception:
                    pass
                store.merge_profiles(dup["id"], account_id)
                store.update_account(dup["id"], nickname=nickname, roles=roles,
                                     status="ready", last_login_at=time.time())
                store.update_account(account_id, status="need_login",
                                     login_expired_at=time.time(),
                                     login_expired_reason="登录未完成（记录已保留）")
                job.account_id = dup["id"]
                # 登录后自动合并同名账号（防止昵称细微差异留下重复）
                try:
                    # ★ 不再按昵称自动合并！
                    #   用户反馈：昵称是「用户+一串数字」、没有头像的豆包号，
                    #   添加后刷新就消失了。原因是 merge_after_login ->
                    #   merge_duplicates(nickname=...) 会**按昵称**把同名的号合并成一个，
                    #   把新加的那个删掉。豆包默认昵称很容易撞，所以这里一律不自动合并，
                    #   要合并请用「检查账号」里的手动合并。
                    m = {"merged": False, "nickname": nickname}
                    if m.get("merged"):
                        job.log("已自动合并同名账号")
                except Exception as exc:
                    job.log("自动合并跳过：%s" % exc)

                job.set(nickname=nickname, status="success", progress=100,
                        message="豆包登录成功，已并入已有账号：%s" % nickname)
            else:
                # ⚠ 这里要**并集**，不能直接覆盖 —— 否则会把已有的发布号/百应号角色冲掉
                _cur = store.get_account(account_id) or {}
                _roles = sorted(set(_cur.get("roles") or []) | {config.ROLE_DOUBAO})
                store.update_account(account_id, nickname=nickname, roles=_roles,
                                     status="ready", last_login_at=time.time())
                job.set(nickname=nickname, status="success", progress=100,
                        message="豆包账号登录成功：%s" % nickname)
        except (DoubaoCancelled, Stopped):
            job.set(status="stopped", message="已取消登录")
            job.log("豆包登录已取消")
            store.update_account(account_id, status="need_login",
                                 login_expired_at=time.time(),
                                 login_expired_reason="登录未完成（记录已保留）")
        except DoubaoQuotaExceeded as exc:
            # 豆包说「今日视频生成免费次数用完了」——
            # 立刻停任务，并把这个号今天的额度记满（用户要求）。
            try:
                from core import doubaoquota as _dq
                _dq.mark_full(account_id)
            except Exception:
                pass
            job.log("⛔ 豆包额度已用尽（%s），已把该号今天记满" % str(exc)[:60])
            job.set(status="failed",
                    message="豆包今天的免费次数用完了，已把该号额度记满")
            return
        except DoubaoError as exc:
            job.set(status="failed", message=str(exc))
            job.log("豆包登录失败：%s" % exc)
            if not self._mark_need_login_if_real(account_id, exc, "豆包登录失败"):
                job.log("  ⚠ 这不是登录失效，只是这次没登上（网络/页面问题）")
            await self._shoot(page, job)
        except Exception as exc:
            job.set(status="failed", message=str(exc))
            job.log("豆包登录出错：%s" % exc)
            if not self._mark_need_login_if_real(account_id, exc, "豆包登录出错"):
                job.log("  ⚠ 这不是登录失效，只是这次没登上（网络/页面问题）")
            await self._shoot(page, job)
        finally:
            try:
                await asyncio.wait_for(
                    self.browsers.close_context(account_id, force=True), timeout=20)
                job.log("  已关闭登录窗口")
            except Exception:
                pass
            job.finished_at = time.time()
            if config.KEEP_BROWSER_OPEN:
                pass
            elif job.status == "failed":
                job.log("窗口先给你留着，方便自己手动登录；登好后点卡片上的「检测」即可")
            else:
                try:
                    await self.browsers.close_context(job.account_id)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # 豆包网页版生成视频
    # ------------------------------------------------------------------
    def start_doubao_video(self, req: Dict[str, Any], source: str = "manual") -> Dict[str, Any]:
        job = self._new_job(kind="doubao", nickname="豆包生成")
        job.source = source
        job.set(status="pending", progress=0, message="等待开始")
        job.log("已提交豆包网页版生成任务")
        self.runner.submit_task(self._run_doubao_video(job, req), job.id)
        return job.to_dict()


    async def _run_doubao_video(self, job: Job, req: Dict[str, Any]) -> None:
        async with self._browser_slot(job):
            from core.doubao_web import (DoubaoCancelled, DoubaoError,
                                          DoubaoQuotaExceeded, DoubaoWebClient,
                                          pick_account)

            job.set(status="running", progress=3)
            try:
                account = pick_account((req.get("account_id") or "").strip())
                job.log("用这个豆包号：%s" % account.get("display_name"))

                # ---- 今日生成次数（用户要求：一个豆包号一天最多 5 次）----
                from core import doubaoquota

                _qi = doubaoquota.info(account.get("id") or "")
                if _qi["full"]:
                    raise DoubaoError(
                        "这个豆包号今天的生成次数已经用完了（%d/%d）。\n"
                        "可以：换一个豆包号，或者等明天（次数每天自动重置）。\n"
                        "上限可以在 config.py 里改 DOUBAO_DAILY_LIMIT。"
                        % (_qi["count"], _qi["limit"]))
                job.log("今日生成次数：%d/%d（还剩 %d 次）"
                        % (_qi["count"], _qi["limit"], _qi["left"]))
                _first_today = (_qi["count"] == 0)

                # ★ 开窗前先自愈（清死窗口 / 僵尸锁），并给出明确日志与超时
                try:
                    await self.browsers.prepare_account(account["id"])
                except Exception:
                    pass
                job.log("正在打开豆包窗口…")
                # ★ 如果这个号被别的任务占着，先说清楚在等谁（用户反馈：看不到卡在哪）
                try:
                    _lk = getattr(self.browsers, "_guard", {}).get(account["id"])
                    if _lk is not None and _lk.locked():
                        _who = (getattr(self.browsers, "_guard_holder", {})
                                .get(account["id"], ""))
                        job.log("  这个豆包号正被别的任务占用%s —— 最多等 30 秒"
                                % (("（" + str(_who)[:20] + "）") if _who else ""))
                except Exception:
                    pass
                _t0 = time.time()
                try:
                    ctx, page = await asyncio.wait_for(
                        self.browsers.open_context(account["id"]), timeout=75)
                except asyncio.TimeoutError:
                    job.log("  ⛔ 打开豆包窗口超时（75 秒）—— 先把这条作品跳过")
                    raise
                job.log("  豆包窗口已打开（用了 %.1f 秒）" % (time.time() - _t0))
                # 预热：自动化用的是一套全新资料（没缓存），第一次打开百应要现下
                # 大量 JS/接口，紧接着搜索很容易超时。先加载一轮再干活。
                try:
                    await self.browsers.warmup(page, config.DOUBAO_HOME, job.log,
                                       max_seconds=15.0)
                except Exception as _we:
                    job.log("预热跳过：%s" % _we)
                client = DoubaoWebClient(page, ctx, job.log,
                                 account_id=account["id"],
                                 browsers=self.browsers)
                await client.ensure_login(cancel=job.cancel, interactive=False)

                if req.get("probe"):
                    job.log("开始探测豆包网页版页面结构（用来修选择器）…")
                    await page.goto(config.DOUBAO_HOME, wait_until="domcontentloaded", timeout=60_000)
                    await asyncio.sleep(3.5)
                    info = await client.probe()
                    await self._shoot(page, job)
                    job.log("页面地址：%s" % info.get("url", ""))
                    job.log("页面标题：%s" % info.get("title", ""))
                    job.log("页面上的 file input 数量：%s" % info.get("files"))
                    for key, label in (("buttons", "按钮"), ("inputs", "输入框")):
                        job.log("—— 可见%s ——" % label)
                        for it in (info.get(key) or [])[:25]:
                            job.log("   [%s] %s" % (it.get("cls", ""), it.get("text", "")))
                    for v in (info.get("videos") or [])[:6]:
                        job.log("   视频: %s" % v)
                    job.result = {"probe": info, "source": "doubao"}
                    # ★ 用户要求：视频保存完就**把豆包窗口关掉**，
                    #   不然批量跑 10 组会开一堆窗口，电脑扛不住。
                    try:
                        await self.browsers.close_context(account.get("id") or "")
                        job.log("  已关闭豆包窗口（省资源，发布会在另一个窗口）")
                    except Exception:
                        pass

                    job.set(status="success", progress=100, message="页面结构已导出，看下面的日志")
                    return

                images = req.get("images") or []
                image = str(images[0]) if images else ""
                if image:
                    job.log("要用这张图：%s" % image)

                def on_progress(p: int, msg: str) -> None:
                    job.set(progress=p, message=msg)

                _vdur = 0.0
                try:
                    _vdur = float(req.get("video_seconds") or 0)
                except Exception:
                    _vdur = 0.0
                if _vdur:
                    if 4 <= _vdur <= 15:
                        job.log("视频秒数：%.0f 秒（4~15）← 前端传过来了" % _vdur)
                    else:
                        job.log("⚠ 视频秒数 %.0f 不在 4~15 之间，忽略" % _vdur)
                        _vdur = 0.0
                else:
                    job.log("视频秒数：**没填**（用豆包默认）"
                            "—— 如果界面上填了，说明前端没传过来")
                try:
                    info = await client.generate_video(
                        prompt=req.get("prompt") or "",
                        duration=_vdur,
                        image=image,
                        crop_watermark=bool(req.get("crop_watermark", False)),
                        cancel=job.cancel,
                        progress=on_progress,
                        first_today=_first_today,
                        # 三张图一起发：脸图 + 商品截图 + 背景图（用户要求）
                        images=[str(x) for x in (images or []) if x],
                        # ★ 选品车那个「视频生成」勾选（默认不勾 → 直接上传）
                        select_video_mode=bool(req.get("video_generate_first", False)),
                    )
                except Exception as _gexc:
                    try:
                        await client.dump_debug("generate-fail")
                    except Exception:
                        pass
                    raise
                # 生成成功 —— 记一次（用户要求：一天最多 5 次）
                try:
                    _aid2 = account.get("id") or ""
                    _now = doubaoquota.add(_aid2)
                    job.log("今日生成次数 +1，现在 %d/%d"
                            % (_now, doubaoquota.limit()))
                    # ★ 2026-11-05：把额度也写进账号记录，账号库立刻能看到
                    try:
                        store.update_account(
                            _aid2,
                            doubao_video_count=int(_now),
                            doubao_video_limit=int(doubaoquota.limit()),
                            doubao_quota_at=time.time(),
                        )
                    except Exception:
                        pass
                except Exception:
                    pass

                job.result = info
                job.set(status="success", progress=100,
                        message="豆包视频已生成并入库：%s" % info.get("name"))
                job.log("现在可以把这个视频发布到抖音了")
            except (DoubaoCancelled, Stopped):
                job.set(status="stopped", message="已被手动停止")
                job.log("豆包生成任务已停止")
            except DoubaoQuotaExceeded as exc:
                # 豆包说「今日视频生成免费次数用完了」——
                # 立刻停任务，并把这个号今天的额度记满（用户要求）。
                try:
                    from core import doubaoquota as _dq
                    _dq.mark_full(account.get("id") or "")
                except Exception:
                    pass
                job.log("⛔ 豆包额度已用尽（%s），已把该号今天记满" % str(exc)[:60])
                job.set(status="failed",
                        message="豆包今天的免费次数用完了，已把该号额度记满")
                return
            except DoubaoError as exc:
                job.set(status="failed", message=str(exc))
                job.log("豆包生成失败：%s" % exc)
            except Exception as exc:
                _m = str(exc)
                if "不再打开新的浏览器窗口" in _m or "已停止" in _m:
                    job.set(status="stopped", message="已停止（不再开新窗口）")
                    job.log("豆包生成已停止（不会再打开新窗口）")
                else:
                    job.set(status="failed", message="未预期的错误：%s" % exc)
                    job.log("豆包生成出错：%r" % exc)
            finally:
                job.finished_at = time.time()
                if not config.KEEP_BROWSER_OPEN:
                    try:
                        await self.browsers.close_context(job.account_id)
                    except Exception:
                        pass

    # ------------------------------------------------------------------
    # 检测「百应号」的登录态
    # ------------------------------------------------------------------
    async def _run_check_buyin(self, job: Job, account: Dict[str, Any]) -> None:
        from core.buyin import BuyinClient

        account_id = account["id"]
        page = None
        try:
            ctx, page = await self.browsers.open_context(account_id)
            await self._front_page(page, job)
            client = BuyinClient(page, ctx, job.log, account_id=account_id)
            job.log("正在访问抖音电商百应…")
            st = await client.status(cancel=job.cancel)
            job.set(progress=80)
            if st.get("logged_in"):
                # ★ 2026-11-04：已经有昵称就别每次重新抓（抓一次要 2~5 秒）
                _known = (account.get("nickname") or "").strip()
                if _known:
                    nickname = _known
                    job.log("  已有昵称「%s」，跳过重复抓取" % nickname)
                else:
                    info = await client.capture_profile(download_avatar=True)
                    nickname = info.get("nickname") or _known or ""
                roles = sorted(set(account.get("roles") or []) | {config.ROLE_BUYIN})
                store.update_account(
                    account_id, nickname=nickname, roles=roles,
                    status="ready", last_login_at=time.time(),
                )
                job.set(nickname=nickname, status="success", progress=100,
                        message="百应登录有效：%s" % nickname)
                job.log("检测完成，百应登录有效，昵称：%s" % nickname)
            else:
                await asyncio.sleep(2.0)
                again = await client.probe_nickname()
                if again:
                    store.update_account(account_id, nickname=again,
                                         roles=sorted(set(account.get("roles") or [])
                                                      | {config.ROLE_BUYIN}),
                                         status="ready",
                                         last_login_at=time.time())
                    job.set(nickname=again, status="success", progress=100,
                            message="百应登录有效（复核后确认）：%s" % again)
                    job.log("检测完成：复核后确认有效")
                else:
                    store.update_account(
                        account_id, status="need_login",
                        login_expired_reason="检测时读不到昵称（复核仍失败）",
                        login_expired_at=time.time())
                    job.set(status="failed", progress=100,
                            message="百应登录已失效，需要重新登录")
                    job.log("检测完成：复核后仍读不到昵称，判为失效")
        except Exception as exc:
            job.set(status="failed", message=str(exc))
            job.log("百应检测出错：%s" % exc)
            await self._shoot(page, job)
        finally:
            job.finished_at = time.time()
            if not config.KEEP_BROWSER_OPEN:
                try:
                    await self.browsers.close_context(account_id)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # 检测「豆包号」的登录态
    # ------------------------------------------------------------------
    async def _run_check_doubao(self, job: Job, account: Dict[str, Any]) -> None:
        from core.doubao_web import DoubaoWebClient
        from core.doubao_web import _first_visible as _fv

        account_id = account["id"]
        page = None
        try:
            ctx, page = await self.browsers.open_context(account_id)
            await self._front_page(page, job)
            client = DoubaoWebClient(page, ctx, job.log, account_id=account_id,
                                 browsers=self.browsers)
            job.log("这是「豆包号」，正在检测登录状态…")
            # ★ 2026-11-04：已经在豆包站 → 不再重新加载、不再等 3 秒
            _fast = False
            try:
                _u = str(page.url or "")
                if "doubao.com" in _u:
                    _fast = True
                    job.log("  页面已在豆包站，直接检查（不重复加载）")
            except Exception:
                _fast = False
            if not _fast:
                await page.goto(config.DOUBAO_HOME, wait_until="domcontentloaded",
                                timeout=60_000)
                await asyncio.sleep(1.5)
                await client._close_popups(quiet=True)

            logged = await client._is_logged_in()
            job.set(progress=80)
            if logged:
                # ★ 已有昵称就别再抓一遍（抓一次要几秒）
                _known = (account.get("nickname") or "").strip()
                if _known:
                    nickname = _known
                    job.log("  已有昵称「%s」，跳过重复抓取" % nickname)
                    info = {"nickname": _known}
                else:
                    info = await client.capture_profile(download_avatar=True)
                    nickname = info.get("nickname") or _known or ""
                roles = sorted(set(account.get("roles") or []) | {config.ROLE_DOUBAO})
                store.update_account(account_id, nickname=nickname, roles=roles,
                                     status="ready", last_login_at=time.time())
                job.set(nickname=nickname, status="success", progress=100,
                        message="豆包登录有效：%s" % nickname)
                job.log("检测完成：豆包登录有效")
            else:
                await asyncio.sleep(2.0)
                try:
                    again = await client.is_logged_in()
                except Exception:
                    again = False
                if again:
                    store.update_account(account_id, status="ready",
                                         last_login_at=time.time())
                    job.set(status="success", progress=100,
                            message="豆包登录有效（复核后确认）")
                    job.log("检测完成：复核后确认有效")
                else:
                    store.update_account(
                        account_id, status="need_login",
                        login_expired_reason="检测时页面没有登录特征（复核仍失败）",
                        login_expired_at=time.time())
                    job.set(status="failed", progress=100,
                            message="豆包登录已失效，需要重新登录")
                    job.log("检测完成：复核后仍判为失效")
        except Exception as exc:
            job.set(status="failed", message=str(exc))
            job.log("豆包检测出错：%s" % exc)
            await self._shoot(page, job)
        finally:
            job.finished_at = time.time()
            if not config.KEEP_BROWSER_OPEN:
                try:
                    await self.browsers.close_context(account_id)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # 打开窗口（不发布，单纯把浏览器打开给用户看）
    # ------------------------------------------------------------------
    def start_open(self, account_id: str, role: str = "") -> Optional[Dict[str, Any]]:
        account = store.get_account(account_id)
        if account is None:
            return None
        job = self._new_job(kind="open", account_id=account_id, nickname=account.get("nickname", ""))
        job.prefer_role = role
        job.set(status="running", progress=100)
        try:
            _u = config.account_home_url(account, role)
            _l = config.account_home_label(account, role)
            job.log("准备打开%s：%s" % (_l, _u[:70]))
        except Exception:
            pass
        job.log("正在打开 %s 的浏览器窗口…" % account.get("display_name"))
        try:
            if self.browsers.is_open(account["id"]):
                job.log("（这个号已经有窗口开着，会复用；如果前台是别的站，稍等会切过去）")
        except Exception:
            pass
        self.runner.submit_task(self._run_open(job, account), job.id)
        return job.to_dict()

    async def _solo_page(self, page, job=None) -> None:
        """只留下这一页：关掉同一窗口里的其它标签，然后切到前台。"""
        try:
            ctx = page.context
            for _p in list(ctx.pages):
                if _p is page:
                    continue
                try:
                    await _p.close()
                except Exception:
                    pass
        except Exception:
            pass
        await self._front_page(page, job)

    async def _front_page(self, page, job=None, tag: str = "") -> None:
        """把这一页切到窗口前台标签，并把当前网址写进日志（一眼看出打开对没有）。"""
        try:
            await page.bring_to_front()
        except Exception:
            pass
        try:
            _u = str(page.url or "")
            self._last_front = _u
            if job is not None and _u and not _u.startswith("about:"):
                job.log("  当前页面：%s" % _u[:90])
        except Exception:
            pass

    async def _run_open(self, job: Job, account: Dict[str, Any]) -> None:
        """
        只把该账号的浏览器窗口打开，不发布任何东西。

        打开哪个页面**按账号角色决定**（不是一律开抖音创作者中心）：
          发布号 -> 抖音创作者中心
          百应号 -> 抖音电商百应（选品广场）
          豆包号 -> 豆包网页版
        """
        account_id = account["id"]
        prefer = (getattr(job, "prefer_role", "") or "").strip()
        url = config.account_home_url(account, prefer)
        label = config.account_home_label(account, prefer)
        try:
            # ★★ 关键修复：**在创建窗口之前**就按账号登记保护期
            #   以前是导航完 + 睡 3 秒才 mark_manual(hwnd)，
            #   窗口在这 3 秒里已经被守卫沉底了 —— 用户看到的就是
            #   「点开不到一秒就最小化」。
            try:
                from core import winwin as _ww0
                # ★ 用户要求（2026-10-26）：
                #   「点开时除非我手动关闭，要不然绝对不会主动缩小窗口」
                #   所以登记 24 小时保护期，守卫永远不碰手动打开的窗口。
                _ww0.mark_profile_grac(account_id, 86400)
                _ww0.mark_sticky(account_id)      # ★ 永久免疫：卫兵绝不碰它
                # ★★ 关键：点开后 5 分钟内新登记的窗口都算"用户手动打开"
                #   （profile 的 key 是目录路径，跟 account_id 对不上，
                #     必须靠这个时间窗，否则保护期形同虚设）
                _ww0.mark_user_open(300)
            except Exception:
                pass
            # ★ 2026-11-04：先看能不能"秒开" —— 窗口已经开在目标站就直接切前台，
            #   不再关窗重开（那是为了修正错站，不能拿来当常规路径，太慢）。
            _t0 = time.time()
            try:
                _host = _urlhost(url)
                if _host and self.browsers.is_open(account_id):
                    _ctx = self.browsers._contexts.get(account_id)
                    _pages = [x for x in (_ctx.pages if _ctx else []) if not x.is_closed()]
                    for _p in _pages:
                        if _host in str(_p.url or ""):
                            await self._solo_page(_p, job)
                            job.set(status="success", progress=100,
                                    message="窗口已在前台（%.1f 秒）" % (time.time() - _t0))
                            job.log("⏱ 秒开：窗口就在%s，已切到前台（%.1f 秒）"
                                    % (label, time.time() - _t0))
                            job.finished_at = time.time()
                            return
            except Exception:
                pass

            # 已有旧窗口：只有"不在目标站"时才关掉重开
            try:
                if self.browsers.is_open(account_id):
                    job.log("  旧窗口不在目标站，关掉重开一个干净的…")
                    await asyncio.wait_for(
                        self.browsers.close_context(account_id, force=True), timeout=40)
                    await asyncio.sleep(0.5)
            except Exception as _ce:
                job.log("  （关旧窗口失败，继续复用：%s）" % str(_ce)[:50])
            ctx, page = await self.browsers.open_context(account_id)
            await self._solo_page(page, job)
            # ★ 用户要求：主动点「打开窗口」后，**至少 3 分钟**别自动收走。
            #   以前这里没登记"手动优先期"，看门狗 80ms 后就把窗口收回去了，
            #   用户看到的就是"点开不到 2 秒又没了"。
            job.log("这是「%s」，正在打开%s…" % (account.get("role_text") or "账号", label))
            # ★ 修 "Page crashed / STATUS_ACCESS_VIOLATION"：
            #   渲染进程崩了的话，这一页就废了 —— 换一个新页重试。
            _loaded = False
            _last_err = ""
            for _try in range(1, 4):
                try:
                    await page.goto(url, wait_until="domcontentloaded",
                                    timeout=60_000)
                    _loaded = True
                    # ★ 关掉这个窗口里的其它标签（残留的创作者中心之类），只留这一页
                    await self._solo_page(page, job)
                    try:
                        job.log("  当前页面：%s" % str(page.url)[:80])
                    except Exception:
                        pass
                    break
                except Exception as _ge:
                    _last_err = str(_ge)
                    _crashed = ("Page crashed" in _last_err
                                or "crash" in _last_err.lower()
                                or "Target closed" in _last_err)
                    if not _crashed:
                        raise
                    job.log("  ⚠ 页面崩了（第 %d 次），换新页重试…" % _try)
                    try:
                        await page.close()
                    except Exception:
                        pass
                    try:
                        page = await ctx.new_page()
                        try:
                            page.set_default_timeout(
                                config.BROWSER_ACTION_TIMEOUT)
                        except Exception:
                            pass
                        # 给渲染进程一点时间恢复
                        await asyncio.sleep(2.0 + _try)
                    except Exception as _ne:
                        job.log("  换新页也失败：%s" % str(_ne)[:70])
                        break
            if not _loaded:
                raise RuntimeError("页面反复崩溃（STATUS_ACCESS_VIOLATION），"
                                   "最后一次错误：%s" % _last_err[:120])

            # ★ 修：登录失效时站点会**自己跳走**（百应会跳到 douyinec.com
            #   抖音电商官网，不是后台也不是登录页）。
            #   这里拿"目标地址的主机名"和"最终落地的主机名"比一比，
            #   不一致就回到该站点的登录入口，方便直接扫码。
            try:
                from urllib.parse import urlparse as _up

                _want_host = (_up(url).hostname or "").lower()
                _final = str(page.url or "")
                _got_host = (_up(_final).hostname or "").lower()
                if _want_host and _got_host and _want_host != _got_host:
                    job.log("  ⚠ 被跳到了 %s（不是 %s）—— 可能登录失效，"
                            "正在打开登录页…" % (_got_host, _want_host))
                    _entries = []
                    if "jinritemai" in _want_host:
                        _entries = list(getattr(config, "BUYIN_LOGIN_ENTRY_URLS",
                                                []) or [])
                    _ok = False
                    for _u in _entries:
                        try:
                            await page.goto(_u, wait_until="domcontentloaded",
                                            timeout=60_000)
                            await asyncio.sleep(1.5)
                            if (_up(str(page.url or "")).hostname or "").lower() \
                                    == _want_host:
                                _ok = True
                                job.log("  ✅ 已到登录页：%s" % str(page.url)[:80])
                                break
                        except Exception:
                            continue
                    if not _ok:
                        job.log("  ⚠ 登录入口也没跳成功，当前页：%s"
                                % str(page.url)[:80])
            except Exception as _exc:
                job.log("  （检查跳转出错，不影响打开：%s）" % str(_exc)[:60])
            await asyncio.sleep(3.0)
            job.set(status="success", progress=100, message="已打开%s窗口" % label)
            # ★ 2026-11-04：**校验**真正打开的页面是不是目标站点；
            #   不是就关窗口重开一次（旧窗口/旧标签是"总是创作者中心"的元凶）
            try:
                from urllib.parse import urlparse as _up
                _want = _up(url).netloc
                _got = _up(str(page.url or "")).netloc
                if _want and _got and _want not in _got and _got not in _want:
                    job.log("  ⚠ 打开的页面不对（想要 %s，实际 %s），关窗口重开一次…"
                            % (_want, _got))
                    try:
                        await self.browsers.close_context(account_id, force=True)
                    except Exception:
                        pass
                    await asyncio.sleep(1.2)
                    ctx, page = await self.browsers.open_context(account_id)
                    await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                    await self._solo_page(page, job)
                else:
                    job.log("  ✅ 已确认页面是目标站点：%s" % (_got or "(未知)"))
            except Exception as _ve:
                job.log("  （页面校验跳过：%s）" % str(_ve)[:50])
            job.log("窗口已打开：%s" % url)
            # ★ 用户要求：主动点开的窗口至少留 3 分钟不被自动收起。
            #   放在**导航之后**登记，且最多等 1.5 秒 —— 不影响打开速度。
            try:
                from core import winwin as _ww
                _h = 0
                for _i in range(5):
                    _h = _ww.hwnd_of(account_id) or 0
                    if _h:
                        break
                    await asyncio.sleep(0.3)
                if _h:
                    _ww.mark_manual(_h, 86400)  # 手动打开的窗口不自动收
                    _ww.mark_sticky(account_id, _h)   # ★ 这个窗口永久免疫
                    job.log("  这个窗口不会再自动收起（只有你手动关才会关）")
            except Exception:
                pass
        except Exception as exc:
            job.set(status="failed", message="打开窗口失败：%s" % exc)
            job.log("打开窗口出错：%s" % exc)
        finally:
            job.finished_at = time.time()
            # 打开窗口是给用户看的，**不能自动关**

    # ------------------------------------------------------------------
    # 发布
    # ------------------------------------------------------------------
    def start_qc_perm(self, req: Dict[str, Any],
                      source: str = "manual") -> Dict[str, Any]:
        """大千川号：按抖音号昵称，批量申请「商品全域投放权限」。"""
        acc = str(req.get("account_id") or "").strip()
        nick = str(req.get("nickname") or "").strip()
        if not acc:
            raise ValueError("先选一个大千川号")
        job = self._new_job(kind="qianchuan", nickname="千川申请权限")
        job.source = source
        job.set(status="pending", progress=0, message="等待开始")
        job.log("申请权限：大千川号 %s，抖音号「%s」"
                % (acc[-6:], nick or "(页面当前选中)"))
        self.runner.submit_task(self._run_qc_perm(job, acc, nick), job.id)
        return {"ok": True, "job": job.to_dict()}

    async def _run_qc_perm(self, job: Job, acc: str, nick: str) -> None:
        try:
            from core.qianchuan import QianchuanClient
            from core import qc_perm

            job.set(status="running", progress=10, message="打开千川…")
            ctx, page = await self.browsers.open_context(acc)
            cli = QianchuanClient(page, ctx, job.log, account_id=acc)
            await cli.ensure_login(cancel=job.cancel)
            # 进「全域投放 → 推商品」
            try:
                await page.get_by_text("竞价投放", exact=True).first.hover(timeout=6000)
                await asyncio.sleep(1.2)
            except Exception:
                pass
            from core.qianchuan import _click_text, TXT_ALL, TXT_TUI
            await _click_text(page, TXT_ALL, log=job.log)
            await asyncio.sleep(3.5)
            await _click_text(page, TXT_TUI, log=job.log)
            await asyncio.sleep(3.5)
            job.set(progress=40, message="扫描可申请的商品…")
            res = await qc_perm.apply_permissions(page, nick, job.log)
            msg = ("申请成功 %d 个店铺" % len(res.get("applied") or []))
            job.log("  ✅ " + msg)
            if res.get("skipped"):
                job.log("  已申请过：%s" % "、".join(res["skipped"])[:120])
            if res.get("failed"):
                job.log("  失败 %d 个" % len(res["failed"]))
            job.set(status="success", progress=100, message=msg)
        except Exception as exc:
            import traceback as _tb
            job.set(status="failed", message=str(exc)[:200])
            job.log("❌ 申请权限失败：%s" % str(exc)[:160])
            job.log("   （定位）%s" % _tb.format_exc().strip().splitlines()[-3]
                    if _tb.format_exc() else "")
        finally:
            # ★ 用完把窗口关掉（不留浏览器在后台）
            try:
                await self.browsers.close_context(acc)
            except Exception:
                pass

    def start_qc_authorize(self, req: Dict[str, Any],
                           source: str = "manual") -> Dict[str, Any]:
        """给千川号「添加抖音号授权」（抖音号 + 达人合作码，授权时间 180 天）。"""
        acc = str(req.get("account_id") or "").strip()
        did = str(req.get("douyin_id") or "").strip()
        code_txt = str(req.get("coop_code") or "").strip()
        nick = str(req.get("nickname") or "").strip()
        if not acc:
            raise ValueError("先选一个千川号")
        if not did:
            raise ValueError("要授权的抖音号不能为空")
        job = self._new_job(kind="qianchuan", nickname="千川授权抖音号")
        job.source = source
        job.set(status="pending", progress=0, message="等待开始")
        job.log("授权：千川号 %s ← 抖音号 %s（合作码 %s）"
                % (acc[-6:], did, ("***" if code_txt else "(空)")))
        self.runner.submit_task(self._run_qc_authorize(job, acc, did, code_txt, nick), job.id)
        return {"ok": True, "job": job.to_dict()}

    async def _run_qc_authorize(self, job: Job, acc: str, did: str,
                                coop_code: str, nickname: str) -> None:
        try:
            from core import qc_big, qcgroups

            job.set(status="running", progress=15, message="打开千川账户管理…")
            res = await qc_big.add_small(self.browsers, acc, did, coop_code,
                                         job.log, cancel=job.cancel)
            if res.get("ok"):
                nick = str(res.get("nickname") or nickname or "").strip()
                try:
                    qcgroups.add_target(nick or did, did)
                except Exception:
                    pass
                job.log("✅ 授权成功：%s（已记入目标投放号库）"
                        % (nick or did))
                job.set(status="success", progress=100,
                        message="授权成功：%s" % (nick or did))
            else:
                msg = str(res.get("message") or "授权没成功")[:120]
                job.log("❌ 授权失败：%s" % msg)
                job.set(status="failed", message=msg)
        except Exception as exc:
            job.set(status="failed", message=str(exc)[:200])
            job.log("❌ 授权出错：%s" % str(exc)[:160])
        finally:
            try:
                await self.browsers.close_context(acc)
            except Exception:
                pass

    def start_review_publish(self, rid: str, at_ts: float = 0,
                             publish_id: str = "",
                             source: str = "review",
                             delete_after: bool = False) -> Dict[str, Any]:
        """
        审核台：把这条视频发到**指定的发布号**（可定时）。

        ★ 2026-11-01 用户要求：
          · 卡片的发布号可以选，选哪个发哪个
          · 发完**不删卡**；只有「取消发布」才删
          · 同一条视频可以同时发给多个号（各起一个任务，并行开窗）
        """
        from core import review as _rv
        from core import store as _st

        it = _rv.get(rid)
        if not it:
            raise ValueError("这条已经不在审核台里了")
        pid = str(publish_id or it.get("publish_id") or "").strip()
        if not pid:
            raise ValueError("没有可用的发布号")
        acc = _st.get_account(pid) or {}
        ent = _rv.add_publish(rid, pid, str(acc.get("display_name") or ""), at_ts)
        try:
            idx = len(_rv.publishes(rid)) - 1
        except Exception:
            idx = 0

        job = self._new_job(kind="publish", nickname="审核台发布")
        job.source = source
        job.set(status="pending", progress=0, message="等待开始")
        _rv.set_publish(rid, idx, job_id=job.id)
        self.runner.submit_task(self._run_review_publish(job, rid, at_ts, pid, idx, delete_after), job.id)
        return {"ok": True, "job": job.to_dict(), "publish_id": pid}

    async def _run_review_publish(self, job: Job, rid: str, at_ts: float,
                                  publish_id: str, pidx: int,
                                  delete_after: bool = False) -> None:
        from core import review as _rv
        from core import store as _st

        try:
            job.delete_after_publish = bool(delete_after)
        except Exception:
            pass

        def _mark(**kw):
            try:
                _rv.set_publish(rid, pidx, **kw)
            except Exception:
                pass

        try:
            it = _rv.get(rid)
            if not it:
                job.set(status="failed", message="这条已经不在审核台里了")
                job.log("❌ 审核台里找不到这条（可能已被取消）")
                return
            if at_ts and at_ts > time.time():
                import datetime as _dt
                job.log("⏰ 定时发布：等到 %s 再发"
                        % _dt.datetime.fromtimestamp(at_ts).strftime("%m-%d %H:%M"))
                try:
                    job.next_at = float(at_ts)
                except Exception:
                    pass
                _mark(status="queued")
                while time.time() < at_ts:
                    if job.cancel.is_set():
                        raise Stopped()
                    await asyncio.sleep(min(30, max(1, at_ts - time.time())))
                try:
                    job.next_at = 0
                except Exception:
                    pass

            _mark(status="publishing")
            job.set(status="running", progress=20, message="正在打开创作者中心…")
            video = str(it.get("video") or "")
            if not Path(video).is_file():
                _mark(status="failed", error="视频文件不见了")
                job.set(status="failed", message="视频文件不见了")
                return
            acc = _st.get_account(publish_id) or {}
            job.log("发布到：%s" % (acc.get("display_name") or publish_id))
            job.log("  作品简介：%s" % (str(it.get("caption") or "")[:40] or "（空）"))

            # ★ 2026-11-02 用户要求：同一条视频发到不同账号时，
            #   每个号用**随机**的作品简介 + 随机标签（从文案库/标签库抽）
            _cap = ""
            _tags = []
            try:
                from core import library as _lib
                _cap_lib = str(it.get("caption_lib") or "").strip()
                _tag_lib = str(it.get("tag_lib") or "").strip()
                if _cap_lib:
                    _cap = _lib.pick_caption(_cap_lib, "")
                    job.log("  文案库：%s" % _cap_lib)
                if _tag_lib:
                    _tags = _lib.pick_tags(_tag_lib, 3)
                    job.log("  标签库：%s" % _tag_lib)
            except Exception:
                pass
            if not _cap:
                try:
                    _cap = self._fangpin_caption()
                except Exception:
                    _cap = ""
            if not _tags:
                try:
                    from core import tagpool as _tp
                    _tags = _tp.pick_random(3)
                except Exception:
                    _tags = []
            if not _cap:
                _cap = str(it.get("caption") or "")
            if not _tags:
                _tags = list(it.get("tags") or [])
            try:
                job.log("  这个号用随机文案：%s" % (_cap[:36] or "（空）"))
                job.log("  这个号用随机标签：%s" % (" ".join("#" + x for x in _tags) or "（空）"))
            except Exception:
                pass

            res = self.start_publish(
                account_ids=[publish_id], files=[video],
                post_type=config.POST_VIDEO,
                title=str(it.get("title") or "")[:config.COPY_TITLE_MAX],
                caption=_cap,
                tags=_tags,
                mode=config.MODE_PARALLEL,
                cart=str(it.get("cart") or ""),
                short_title=str(it.get("short_title") or ""),
                declare_ai=(it.get("declare_ai") is not False),
                source="review")
            first = (res.get("jobs") or [{}])[0].get("id", "")
            done = await self._wait_sub(first, job, 82, 16, "发布",
                                        stall_limit=240)
            msg = str(getattr(done, "message", "") or "")
            if str(getattr(done, "status", "")) == "success":
                job.log("✅ 已发布：%s" % msg[:80])
                _mark(status="success", error="", ts=time.time())
                _del_after = bool(getattr(job, "delete_after_publish", False))
                if _del_after:
                    try:
                        from pathlib import Path as _P2
                        for f in (_P2(video),
                                  _P2(str(it.get("cover") or "")) if it.get("cover") else None):
                            if f and f.is_file():
                                f.unlink()
                                job.log("  🗑 已删除文件：%s" % f.name)
                        _rv.remove(rid)
                        job.log("  🗑 已从审核台移除这条卡片")
                        job.set(status="success", progress=100,
                                message="已发布（已删除审核台记录与文件）")
                    except Exception as _de:
                        job.log("  ⚠ 删除审核台记录失败：%s" % str(_de)[:100])
                        job.set(status="success", progress=100,
                                message="已发布（删除失败：%s）" % str(_de)[:60])
                else:
                    # ★ 默认：发完不删卡
                    job.set(status="success", progress=100,
                            message="已发布（卡片保留）")
            else:
                job.log("❌ 发布失败：%s" % msg[:120])
                _mark(status="failed", error=msg[:200])
                job.set(status="failed", message="发布失败（可重试）")
        except Stopped:
            _mark(status="stopped", error="已取消")
            raise
        except Exception as exc:
            _mark(status="failed", error=str(exc)[:200])
            job.set(status="failed", message=str(exc)[:200])
            job.log("❌ 审核台发布出错：%s" % str(exc)[:160])

    def stop_review_card(self, rid: str) -> int:
        """审核台「取消发布」：先停掉这条卡片上所有在跑/排队的任务。"""
        from core import review as _rv
        n = 0
        for jid in _rv.running_jobs(rid):
            try:
                job = self.get(jid)
                if job:
                    job.cancel.set()
                    n += 1
            except Exception:
                pass
        return n

    def start_publish(
        self,
        account_ids: Sequence[str],
        files: Sequence[str],
        post_type: str = config.POST_VIDEO,
        title: str = "",
        caption: str = "",
        tags: Optional[Sequence[str]] = None,
        mode: str = config.MODE_PARALLEL,
        cart: str = "",
        source: str = "",
            cover: str = "",
        cover_h: str = "",
        music: str = "",
        music_file: str = "",
        music_hot: bool = False,
        short_title: str = "",
        declare_ai: bool = True,
        schedule_at: str = "",
    ) -> Dict[str, Any]:
        accounts: List[Dict[str, Any]] = []
        for aid in account_ids:
            acc = store.get_account(aid)
            if acc is None:
                raise ValueError("账号不存在：%s" % aid)
            accounts.append(acc)
        if not accounts:
            raise ValueError("请至少选择一个账号")

        files = [str(f) for f in (files or []) if f]
        if post_type not in config.POST_TYPES:
            raise ValueError("不支持的作品类型：%s" % post_type)

        # 按作品类型校验文件
        if post_type == config.POST_VIDEO:
            if len(files) != 1:
                raise ValueError("视频作品需要且只能有 1 个视频文件")
        elif post_type == config.POST_IMAGE:
            if not (config.IMAGE_MIN <= len(files) <= config.IMAGE_MAX):
                raise ValueError(
                    "图文作品需要 %d~%d 张图片，当前 %d 张" % (config.IMAGE_MIN, config.IMAGE_MAX, len(files))
                )
        for f in files:
            if not Path(f).is_file():
                raise ValueError("文件不存在：%s" % f)

        type_label = config.POST_TYPE_LABELS.get(post_type, post_type)
        mode = mode if mode in config.PUBLISH_MODES else config.MODE_PARALLEL

        jobs: List[Job] = []
        for acc in accounts:
            job = self._new_job(
                kind="publish",
                account_id=acc["id"],
                nickname=acc.get("display_name", ""),
                title=title,
            )
            job.post_type = post_type
            job.publish_mode = mode
            job.source = source
            job.cart = cart
            job.set(status="pending", progress=0, message="等待开始")
            job.log(
                "已排队（%s作品 · %s），账号：%s"
                % (type_label, config.PUBLISH_MODE_LABELS[mode], acc.get("display_name"))
            )
            jobs.append(job)

        # ⚠ 封面必须在这里传下去 ——
        # 之前漏了这一跳，导致前面写的封面代码全是死代码，从来没执行过
        # （用户反馈"封面一直设置不上"，根因就是这个）。
        self.runner.submit_task(
            self._run_publish_group(
                jobs, accounts, files, post_type, title, caption, list(tags or []),
                mode, cart, cover, cover_h, music, music_file, music_hot,
                short_title, declare_ai, schedule_at,
            ), job.id)
        if cover or cover_h:
            for j in jobs:
                j.log("发布时会设置封面：%s%s"
                      % ("竖版 " if cover else "", "横版" if cover_h else ""))
        if music or music_file or music_hot:
            how = ("用发布页的热门音乐" if music_hot else
                   ("搜「%s」" % music if music else "") or
                   ("上传 %s" % Path(music_file).name if music_file else ""))
            for j in jobs:
                j.log("发布时会配背景音乐：%s" % how)
        return {"jobs": [j.to_dict() for j in jobs], "count": len(jobs), "mode": mode,
                "cart": cart, "cover": bool(cover or cover_h)}

    async def _run_publish_group(
        self,
        jobs: List[Job],
        accounts: List[Dict[str, Any]],
        files: List[str],
        post_type: str,
        title: str,
        caption: str,
        tags: List[str],
        mode: str,
        cart: str = "",
        cover: str = "",
        cover_h: str = "",
        music: str = "",
        music_file: str = "",
        music_hot: bool = False,
        short_title: str = "",
        declare_ai: bool = True,
        schedule_at: str = "",
    ) -> None:
        semaphore = None
        if mode == config.MODE_SEQUENTIAL:
            # 串行：一个账号发完，下一个才开始（同时只开一个浏览器窗口）
            semaphore = asyncio.Semaphore(1)
            for job in jobs:
                job.log("串行模式：等上一个账号发布完成后开始（当前排第 %d 位）" % (jobs.index(job) + 1))
        elif config.MAX_PARALLEL > 0:
            semaphore = asyncio.Semaphore(config.MAX_PARALLEL)

        async def one(job: Job, acc: Dict[str, Any]) -> None:
            if semaphore is not None:
                async with semaphore:
                    await self._run_publish(job, acc, files, post_type, title, caption,
                                            tags, mode, cart, cover, cover_h,
                                            music, music_file, music_hot,
                                            short_title, declare_ai,
                                            schedule_at)
            else:
                await self._run_publish(job, acc, files, post_type, title, caption,
                                        tags, mode, cart, cover, cover_h,
                                        music, music_file, music_hot,
                                        short_title, declare_ai, schedule_at)

        results = await asyncio.gather(
            *[one(j, a) for j, a in zip(jobs, accounts)], return_exceptions=True
        )
        for job, res in zip(jobs, results):
            if isinstance(res, Exception):
                job.set(status="failed", message=str(res))
                job.log("任务异常：%s" % res)
                job.finished_at = time.time()


    async def _run_publish(
        self,
        job: Job,
        acc: Dict[str, Any],
        files: List[str],
        post_type: str,
        title: str,
        caption: str,
        tags: List[str],
        mode: str,
        cart: str = "",
        cover: str = "",
        cover_h: str = "",
        music: str = "",
        music_file: str = "",
        music_hot: bool = False,
        short_title: str = "",
        declare_ai: bool = True,
                           schedule_at: str = "") -> None:
        async with self._browser_slot(job):
            if job.cancel.is_set():
                job.set(status="stopped", message="已停止", finished_at=time.time())
                return

            job.set(status="running", progress=2)
            account_id = acc["id"]
            page = None
            try:
                job.log("启动独立窗口（账号：%s）…" % acc.get("display_name"))
                ctx, page = await self.browsers.open_context(account_id)
                try:
                    await self.browsers.warmup(page, config.PUBLISH_HOME, job.log,
                                       max_seconds=8.0)
                except Exception:
                    pass
                client = DouyinClient(page, ctx, job.log, account_id=account_id)

                job.log("检查登录态…")
                st = await client.status()
                if not st["logged_in"]:
                    store.update_account(account_id, status="need_login")
                    job.set(status="failed", message="该账号未登录或登录已失效，请重新登录")
                    job.log("未登录，任务终止")
                    await self._shoot(page, job)
                    return

                if st.get("nickname") and st["nickname"] != acc.get("nickname"):
                    # 昵称变了（用户改过名），同步一下
                    store.update_account(account_id, nickname=st["nickname"])
                    job.set(nickname=st["nickname"])
                if st.get("avatar_url") and not store.avatar_path(account_id).is_file():
                    if await client.download_avatar(st["avatar_url"], account_id):
                        job.log("已捕获账号头像")
                store.update_account(account_id, status="ready")

                job.log("登录有效，昵称：%s" % (st.get("nickname") or acc.get("nickname")))
                if cover or cover_h:
                    job.log("发布时会设置封面：%s%s"
                            % ("竖版 " if cover else "", "横版" if cover_h else ""))
                if cart:
                    job.log("发布时会挂购物车商品：%s" % cart)
                    job.log("（购物车检测会自己往下滚并重试等待，别急）")
                type_label = config.POST_TYPE_LABELS.get(post_type, post_type)
                if post_type == config.POST_VIDEO:
                    job.log("开始上传视频：%s" % Path(files[0]).name)
                else:
                    job.log("开始上传 %d 张图片" % len(files))

                result = await client.publish_post(
                    post_type=post_type,
                    files=files,
                    title=title,
                    caption=caption,
                    tags=tags,
                    cancel=job.cancel,
                    cart=cart,
                    cover=cover,
                    cover_h=cover_h,
                    music=music,
                    music_file=music_file,
                    music_hot=music_hot,
                    short_title=short_title,
                    declare_ai=declare_ai,
                    schedule_at=schedule_at,
                    progress=lambda p: job.set(progress=p),
                )

                store.update_account(account_id, last_publish_at=time.time())

                # 购物车结果：没权限就明确提醒，但作品照发
                cart_info = (result or {}).get("cart") or {}
                if cart and not cart_info.get("added"):
                    if cart_info.get("has_feature") is False:
                        job.set(
                            status="success",
                            progress=100,
                            message="%s作品发布成功，但**该账号「添加标签」里没有「购物车」**，未带购物车"
                            % type_label,
                        )
                        job.log("⚠ 该账号「添加标签」下拉里没有「购物车」，作品已发布但不带购物车")
                        job.log("⚠ 需要先开通带货权限，「添加标签」里才会出现「购物车」选项")
                    else:
                        job.set(
                            status="success",
                            progress=100,
                            message="%s作品发布成功，但购物车没挂上：%s"
                            % (type_label, cart_info.get("message") or "未知原因"),
                        )
                        job.log("⚠ 作品已发布，但购物车没挂上")
                    job.cart_added = False
                    job.cart_note = cart_info.get("message") or ""
                elif cart and cart_info.get("added"):
                    job.set(
                        status="success",
                        progress=100,
                        message="%s作品发布成功，已带上购物车商品" % type_label,
                    )
                    job.cart_added = True
                    job.log("✅ %s 的%s作品发布成功（已带购物车）"
                            % (st.get("nickname") or acc.get("display_name"), type_label))
                else:
                    job.set(status="success", progress=100, message="%s作品发布成功" % type_label)
                    job.log("✅ %s 的%s作品发布成功"
                            % (st.get("nickname") or acc.get("display_name"), type_label))

            except Stopped:
                job.set(status="stopped", message="已被手动停止")
                job.log("任务已手动停止")
            except CartLimitExceeded as exc:
                # ★ 购物车额度用完：不发布这条，给账号打标识，让上层停组
                job.set(status="failed",
                        message="⛔ 该发布号购物车额度已用完（%s）—— 本条未发布，任务已停止"
                                % str(exc)[:60])
                job.log("⛔ 该发布号购物车额度已用完 —— 本条作品不发布，任务停止")
                try:
                    store.update_account(account_id, cart_limit=True,
                                         cart_limit_text=str(exc)[:80],
                                         cart_limit_at=time.time())
                except Exception:
                    pass
                await self._shoot(page, job)
            except CartRejected as exc:
                # ★ 商品不可推广（平台测试商品等）：这条不发，商品记黑名单
                job.set(status="failed",
                        message="商品不可推广，本条未发布：%s" % str(exc)[:80])
                job.log("⛔ 商品不可推广，本条作品不发布：%s" % str(exc)[:100])
                job.cart_rejected = str(exc)[:120]
                await self._shoot(page, job)
            except DouyinError as exc:
                job.set(status="failed", message=str(exc))
                job.log("发布失败：%s" % exc)
                await self._shoot(page, job)
            except Exception as exc:
                job.set(status="failed", message="未预期的错误：%s" % exc)
                job.log("未预期的错误：%r" % exc)
                await self._shoot(page, job)
            finally:
                job.finished_at = time.time()
                if not config.KEEP_BROWSER_OPEN:
                    try:
                        await self.browsers.close_context(account_id)
                    except Exception:
                        pass

    # ------------------------------------------------------------------
    async def _shoot(self, page, job: Job) -> None:
        """失败时截个图，方便排查。"""
        if page is None:
            return
        try:
            path = config.LOG_DIR / ("%s.png" % job.id)
            await page.screenshot(path=str(path))
            job.screenshot = "/logs/%s.png" % job.id
            job.log("已保存失败截图：%s" % job.screenshot)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # AI 生成视频
    # ------------------------------------------------------------------
    def start_generate(self, req: Dict[str, Any], source: str = "manual") -> Dict[str, Any]:
        title = (req.get("prompt") or "").strip()
        job = self._new_job(
            kind="generate",
            nickname=(title[:16] + "…") if len(title) > 16 else (title or "AI 生成视频"),
        )
        job.post_type = "video"
        job.source = source
        job.title = title[:60]
        job.set(status="pending", progress=0, message="等待开始")
        job.log("已提交 AI 视频生成任务（%s 秒）" % req.get("duration", 5))
        self.runner.submit_task(self._run_generate(job, req), job.id)
        return job.to_dict()

    async def _run_generate(self, job: Job, req: Dict[str, Any]) -> None:
        from core.video_gen import GenCancelled, VideoGenError, VideoService

        job.set(status="running", progress=2)
        try:
            service = VideoService()
            result = await service.generate(
                req,
                log=job.log,
                cancel=job.cancel,
                progress=lambda p: job.set(progress=p),
            )
            job.result = result
            job.set(
                status="success",
                progress=100,
                message="生成完成：%s（%s）" % (result["name"], result["size_text"]),
            )
            job.log("视频已存进素材库，可以直接发布到抖音")
        except GenCancelled:
            job.set(status="stopped", message="已被手动停止")
            job.log("生成任务已停止")
        except VideoGenError as exc:
            job.set(status="failed", message=str(exc))
            job.log("生成失败：%s" % exc)
        except Exception as exc:
            job.set(status="failed", message="未预期的错误：%s" % exc)
            job.log("生成出错：%r" % exc)
        finally:
            job.finished_at = time.time()

    # ------------------------------------------------------------------
    # 安装 ffmpeg（只有要拼 15 秒时才需要）
    # ------------------------------------------------------------------
    def start_ffmpeg_install(self) -> Dict[str, Any]:
        job = self._new_job(kind="ffmpeg", nickname="下载 ffmpeg")
        job.set(status="running", progress=5)
        job.log("准备下载 ffmpeg…")
        self.runner.submit_task(self._run_ffmpeg_install(job), job.id)
        return job.to_dict()

    async def _run_ffmpeg_install(self, job: Job) -> None:
        from core.video_gen import VideoGenError, download_ffmpeg

        try:
            path = await asyncio.to_thread(download_ffmpeg, job.log)
            job.set(status="success", progress=100, message="ffmpeg 已就绪")
            job.log("安装完成：%s" % path)
            job.result = {"ffmpeg": path}
        except VideoGenError as exc:
            job.set(status="failed", message=str(exc))
            job.log("安装失败：%s" % exc)
        except Exception as exc:
            job.set(status="failed", message="未预期的错误：%s" % exc)
            job.log("安装出错：%r" % exc)
        finally:
            job.finished_at = time.time()

    # ------------------------------------------------------------------
    # 百应选品：搜索商品 / 按链接提取商品图
    # ------------------------------------------------------------------
    # ======================================================================
    # 选品（爬选品广场）
    # ======================================================================
    def start_picks(self, req: Dict[str, Any], source: str = "manual") -> Dict[str, Any]:
        """按提示词爬百应选品广场（按销量排序），结果存本地供界面展示。"""
        prompt = (req.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("请先填要选的品类（提示词）")
        job = self._new_job(kind="picks", nickname="选品：%s" % prompt[:14])
        job.source = source
        job.set(status="pending", progress=0, message="等待开始")
        job.log("已提交选品任务：%s" % prompt)
        self.runner.submit_task(self._run_picks(job, dict(req or {}, source=source)), job.id)
        return job.to_dict()


    async def _run_qianchuan_for_group(self, job: "Job",
                                       g: Dict[str, Any]) -> bool:
        """
        给刚发的这个作品跑一次千川全域投放。

        返回 True = 需要停下这一组（登录失效 / 达到上限）
        返回 False = 继续（成功，或只是某一步没点成）

        用户确认的规则：
          · 每组各自选千川号
          · 每发一个作品跑一次
          · 千川失败**不影响**已发布的作品
        """
        from core import qianchuan as qc

        qc_id = (g.get("qianchuan_account_id") or "").strip()
        if not qc_id:
            job.log("  ⚠ 勾了千川投放但没选千川号 —— 跳过")
            return False
        try:
            _roi = float(g.get("qc_roi") or 0)
        except Exception:
            _roi = 0.0
        try:
            _budget = float(g.get("qc_budget") or 0)
        except Exception:
            _budget = 0.0
        acc = store.get_account(qc_id)
        if acc is None:
            job.log("  ⚠ 千川号不存在（%s）—— 跳过" % qc_id)
            return False
        job.log("  【千川】用号「%s」做全域投放（ROI=%g，预算=%g 元）"
                % (acc.get("display_name") or qc_id,
                   _roi or config.QC_ROI_DEFAULT,
                   _budget or config.QC_BUDGET_DEFAULT))
        ctx = None
        try:
            ctx, page = await self.browsers.open_context(qc_id)
            client = qc.QianchuanClient(page, ctx, job.log, account_id=qc_id)
            await client.run_campaign(roi=_roi, budget=_budget, cancel=job.cancel)
            job.log("  ✅ 千川全域投放已发布计划")
            return False
        except qc.QCLoginExpired as exc:
            job.log("  ❌ 千川登录态失效：%s" % str(exc)[:80])
            job.log("     已给该千川号标记「需要重新登录」，这一组停下")
            try:
                store.update_account(qc_id, status="need_login",
                                     status_text="需要重新登录")
            except Exception:
                pass
            return True
        except qc.QCLimitReached as exc:
            job.log("  ⛔ 千川已达添加上限：%s" % str(exc)[:80])
            job.log("     已给该千川号打「投放到上限」标识，这一组停下")
            try:
                store.update_account(qc_id, qc_limit=True,
                                     qc_limit_text=str(exc)[:80])
            except Exception:
                pass
            return True
        except Exception as exc:
            job.log("  ⚠ 千川这一步没成功（不影响已发布的作品）：%s"
                    % str(exc)[:100])
            return False
        finally:
            try:
                await self.browsers.close_context(qc_id)
            except Exception:
                pass

    async def _picks_from_douyin(self, job: "Job",
                                 req: Dict[str, Any]) -> None:
        """
        按**目标抖音号**选品（用户需求2）。

        用「账号库里可操控的抖音号」打开目标号主页 → 逐个作品 →
        读购物车里的商品（图 + 链接）→ 去重 → 存进选品库。

        与关键词选品完全一致的后续行为：能复制链接、能一键发布。
        调用方已持有 _browser_slot，这里不再套一层。
        """
        from core import picks as picks_store
        from core.douyin_web import DouyinWebCancelled, DouyinWebClient

        target = (req.get("target_douyin") or "").strip()
        dy_id = (req.get("douyin_account_id") or "").strip()
        limit = int(req.get("top") or 10)
        if not target:
            raise ValueError("请填目标抖音号")
        if not dy_id:
            raise ValueError("请选一个用来操作的抖音号")
        acc = store.get_account(dy_id)
        if acc is None:
            raise ValueError("选中的抖音号不存在")
        limit = max(1, min(50, limit))

        job.log("按抖音号选品：目标「%s」 用号「%s」 要 %d 个商品"
                % (target, acc.get("display_name") or dy_id, limit))
        sid = picks_store.new_set_id("抖音号_" + target)
        items: List[Dict[str, Any]] = []
        seen = set()
        n = 1
        scan_max = 1 + 40
        fail_streak = 0
        client = None
        try:
            ctx, page = await self.browsers.open_context(dy_id)
            client = DouyinWebClient(page, ctx, job.log, account_id=dy_id)
            try:
                await client.ensure_login(cancel=job.cancel, interactive=False)
            except LoginExpired as exc:
                self._handle_login_expired(job, acc, exc)
                return
            job.set(progress=8)

            ok = await client.search_user(target, cancel=job.cancel)
            if not ok:
                raise ValueError("没搜到抖音号「%s」" % target)
            home = await client._find_user_link(target)
            if not home:
                raise ValueError("没拿到「%s」的主页地址" % target)
            job.log("  进入目标主页：%s" % home[:90])
            await page.goto(home, wait_until="domcontentloaded", timeout=60_000)
            # ★ 主页也可能返回 502（用户截图）——退回去用搜索框重来一次
            try:
                if await client._is_error_page():
                    job.log("  ⚠ 目标主页 502 —— 返回后用搜索框重新搜")
                    await client._search_by_box(target, cancel=job.cancel)
                    home2 = await client._find_user_link(target)
                    if home2:
                        await page.goto(home2, wait_until="domcontentloaded",
                                        timeout=60_000)
                        home = home2
                        job.log("  重新进入主页：%s" % home2[:80])
            except Exception as _e2:
                job.log("  （主页重试没成功，继续：%s）" % str(_e2)[:50])
            await asyncio.sleep(5.0)
            client._attach_product_capture()
            job.set(progress=15)

            # ★ 用户要求（2026-10-28）：把**用选品抓过商品的抖音号**记下来
            #   （头像 + 昵称），选品页点一下就能录入
            try:
                from core import picksdy as _pdy
                _pf = await client.capture_profile(download_avatar=True,
                                                   goto_self=False)
                _nick = str((_pf or {}).get("nickname") or "").strip()
                _av = str((_pf or {}).get("avatar") or "").strip()
                _did = str((_pf or {}).get("douyin_id") or "").strip() or target
                if _nick or _av:
                    _pdy.touch(_did, nickname=_nick, avatar_file=_av)
                    job.log("  已记录选品抖音号：%s（%s）"
                            % (_nick or "?", _did))
                else:
                    job.log("  （没读到目标号昵称/头像，先按抖音号记下来）")
                    _pdy.touch(target, nickname="", avatar_file="")
            except Exception as _pe:
                job.log("  （记录选品抖音号失败：%s）" % str(_pe)[:60])

            # ★ 用户要求：**抓前 N 个作品**的购物车商品（N = 作品数量）
            #   · 不管这个作品以前有没有抓过/仿过，都照样抓
            #   · 没挂商品的也算一个作品位置
            #   · 每次点下一个作品之前，**先回到作者主页**再点 ——
            #     否则停在作品页里，主页的作品格子根本不在 DOM 里
            while n <= limit and n <= scan_max:
                if job.cancel.is_set():
                    raise Stopped()
                job.set(progress=15 + int(60 * (n - 1) / max(1, limit)))
                try:
                    if job.cancel.is_set():
                        raise Stopped()
                    await page.goto(home, wait_until="domcontentloaded",
                                    timeout=60_000)
                    await asyncio.sleep(3.0)
                    if job.cancel.is_set():
                        raise Stopped()
                except Exception as exc:
                    job.log("  回主页有点慢（继续）：%s" % str(exc)[:60])
                try:
                    url = await client.open_work(n, cancel=job.cancel)
                except DouyinWebCancelled:
                    raise
                except Exception as exc:
                    fail_streak += 1
                    job.log("  第 %d 个作品打不开（%s），往下找"
                            % (n, str(exc)[:60]))
                    if fail_streak >= 3:
                        job.log("  ❌ 连续 3 个作品都打不开，停下")
                        break
                    n += 1
                    continue
                fail_streak = 0
                await asyncio.sleep(2.5)
                try:
                    got = await client._extract_cart_product(cancel=job.cancel)
                except Exception:
                    got = {}
                got = got or {}
                pid = str(got.get("product_id") or "").strip()
                if not pid:
                    job.log("  第 %d 个作品没挂商品（作品位置照样算一个）" % n)
                    n += 1
                    continue
                # 用户要求：重复抓过的商品也要入库，不要因为抓过就丢掉
                # （否则 10 个作品只入库 1 个）。这里如实记录，只打 dup 标记。
                _dup = pid in seen
                if _dup:
                    job.log("  第 %d 个作品的商品 %s 是重复的，按要求也入库"
                            % (n, pid))
                seen.add(pid)
                _link = (got.get("link") or "").strip()
                if not _link and pid:
                    # 兜底：商品详情链接（一键发布/复制链接都用它）
                    _link = ("https://haohuo.jinritemai.com/ecommerce/trade/"
                             "detail/index.html?id=%s" % pid)
                rec = {
                    "title": (got.get("title") or "").strip(),
                    "price": float(got.get("price") or 0),
                    "product_id": pid,
                    # ★ save_set 的字段名是 url —— 以前写 link，被白名单丢掉了
                    "url": _link,
                    "url_pipeline": _link,
                    "image_url": (got.get("image") or "").strip(),
                    "from_douyin": target,
                    "work_url": (url or "").strip(),
                    "source_kind": "douyin",
                    "dup": _dup,
                }
                items.append(rec)
                job.log("  ✅ 第 %d 个商品：%s"
                        % (len(items), (rec["title"] or pid)[:34]))
                n += 1

            if not items:
                raise ValueError(
                    "没抓到任何商品 —— 目标「%s」的作品里可能都没挂购物车"
                    % target)

            job.set(progress=80)
            job.log("抓到 %d 个商品，正在把商品图存到本地…" % len(items))
            items = await self._save_pick_images(client, items, sid, job)
            doc = picks_store.save_set(
                items, prompt="抖音号:" + target,
                account=acc.get("display_name") or "",
                source="douyin", top=limit, set_id=sid, sort_by="")
            picks_store.mark_run("成功 %d 个" % doc["count"])
            job.result = {"set": doc, "source": "picks"}
            job.set(status="success", progress=100,
                    message="按抖音号选品完成：%d 个商品" % doc["count"])
            job.log("✅ 完成：%d 个商品已入库（可以复制链接 / 一键发布）"
                    % doc["count"])
        except (DouyinWebCancelled, Stopped):
            job.set(status="stopped", message="已停止")
        except LoginExpired as exc:
            self._handle_login_expired(job, acc, exc)
        except Exception as exc:
            job.log("❌ 按抖音号选品失败：%s" % str(exc)[:140])
            job.set(status="failed", message=str(exc)[:140])
        finally:
            try:
                await self.browsers.close_context(dy_id)
            except Exception:
                pass

    async def _run_picks(self, job: Job, req: Dict[str, Any]) -> None:
        async with self._browser_slot(job):
            from core import picks as picks_store
            from core.buyin import BuyinCancelled, BuyinClient, BuyinError, pick_account

            job.set(status="running", progress=3)

            # ★ 需求2：来源二选一
            #   keyword（默认，老逻辑：关键词 + 百应号抓热销商品）
            #   douyin （新增：目标抖音号 + 用哪个抖音号 + 作品数量
            #            -> 逐作品读购物车商品 -> 入库）
            if (req.get("source_kind") or "").strip() == "douyin":
                await self._picks_from_douyin(job, req)
                return

            prompt = (req.get("prompt") or "").strip()
            top = int(req.get("top") or 20)
            source = req.get("source") or "manual"
            account = pick_account((req.get("account_id") or "").strip())
            job.log("选品账号：%s" % account.get("display_name"))
            sid = picks_store.new_set_id(prompt)
            try:
                ctx, page = await self.browsers.open_context(account["id"])
                # 预热：自动化用的是一套全新资料（没缓存），第一次打开百应要现下
                # 大量 JS/接口，紧接着搜索很容易超时。先加载一轮再干活。
                try:
                    await self.browsers.warmup(page, config.BUYIN_HOME, job.log)
                except Exception as _we:
                    job.log("预热跳过：%s" % _we)
                try:
                    client = BuyinClient(page, ctx, job.log)
                    try:
                        await client.ensure_login(cancel=job.cancel, interactive=False)
                    except LoginExpired as exc:
                        self._handle_login_expired(job, account, exc)
                        return
                    job.set(progress=20)
                    job.log("进入选品广场，按「%s」搜索并按销量排序…" % prompt)
                    sort_by = (req.get("sort_by") or "").strip()
                    items = await client.scrape_picks(prompt, limit=top, cancel=job.cancel,
                                                      sort_by=sort_by)
                    if not items:
                        netmsg = await client._net_error_text()
                        if netmsg:
                            raise BuyinError(
                                "页面加载不出来（提示：%s）—— 这是**网络问题**，"
                                "不是关键词的问题。检查网络后重试。" % netmsg)
                        raise BuyinError(
                            "没抓到商品。可能这个词太窄、或者页面结构变了 —— "
                            "可以换个大一点的品类词再试。")
                    job.set(progress=60)
                    job.log("抓到 %d 个，正在把商品图存到本地…" % len(items))
                    items = await self._save_pick_images(client, items, sid, job)
                    job.set(progress=88)

                    # ⚠ 以前这里**无条件**按销量重排 —— 结果就是：不管页面上按什么排的，
                    #   入库前顺序都被改成销量序，用户选「佣金率」抓完看到的还是销量排序，
                    #   这个排序功能等于没有。现在按 sort_by 决定：
                    #     · 销量     -> 按销量数值排（页面已点过，这里再兜一次）
                    #     · 佣金率/售价 -> 按对应字段排
                    #     · 空（随机）-> **保留页面顺序，一个都不排**
                    #   ⚠ 空串（用户"都不勾"=随机）**绝对不能排** ——
                    #     一排就变成销量序了，那就不是随机了。
                    if sort_by == "sales":
                        items.sort(key=lambda x: -(x.get("sales_num") or 0))
                    elif sort_by == "commission":
                        items.sort(key=lambda x: -(x.get("commission_rate") or 0))
                    elif sort_by == "price":
                        items.sort(key=lambda x: (x.get("price") or 0))
                    # 达人数没有对应字段，保留页面顺序
                    doc = picks_store.save_set(items, prompt=prompt,
                                               account=account.get("display_name", ""),
                                               source=source, top=top, set_id=sid,
                                               sort_by=sort_by)
                    picks_store.mark_run("成功 %d 个" % doc["count"])
                    job.result = {"set": doc, "source": "picks"}
                    sort_word = {"sales": "按销量", "commission": "按佣金率",
                                 "price": "按售价", "creators": "按带货达人数"}.get(
                                     sort_by, "随机")
                    job.log("✅ 已入库 %d 个商品（%s，存到 data/picks/%s.json）"
                            % (doc["count"], sort_word, sid))
                    job.set(status="success", progress=100,
                            message="抓到 %d 个商品（%s），去「选品」页看"
                                    % (doc["count"], sort_word))
                finally:
                    try:
                        await client.close_all_buyin_pages()
                    except Exception:
                        pass
                    if not getattr(config, "KEEP_BROWSER_OPEN", False):
                        try:
                            await self.browsers.close_context(account["id"])
                        except Exception:
                            pass
            except (BuyinCancelled, Stopped):
                job.set(status="stopped", message="已停止")
                try:
                    picks_store.mark_run("已停止")
                except Exception:
                    pass
            except Exception as exc:
                job.set(status="failed", message=str(exc)[:180])
                job.log("选品失败：%s" % exc)
                try:
                    picks_store.mark_run("失败：%s" % str(exc)[:60])
                except Exception:
                    pass

    async def _save_pick_images(self, client: Any, items: List[Dict[str, Any]],
                                sid: str, job: Job) -> List[Dict[str, Any]]:
        """
        把商品图下载到 data/picks/img/。

        为什么不在界面里直接引用百应的图片地址：
          那些地址基本都带防盗链 / 时效签名，界面加载会 403 或过一会儿就失效。
          用浏览器自带的 request（带着登录 cookie）抓下来最稳。
        """
        from core import picks as picks_store

        picks_store.ensure_dirs()
        ok = 0
        for i, it in enumerate(items):
            url = (it.get("image_url") or "").strip()
            # ★ 已经是**本地文件名**（截图直接存进素材库的那种）就不用下载了。
            #   以前拿文件名去 request.get()，必然失败，白跑一趟还报"存下 0 张"，
            #   让人以为截图没成功 —— 其实图早就在素材库里了。
            if url and not url.startswith("http"):
                it["image"] = it.get("image") or url
                it.setdefault("image_source", "upload")
                ok += 1
                continue
            if not url:
                # 有的记录只有 image（本地文件名）
                img = (it.get("image") or "").strip()
                if img and not img.startswith("http"):
                    it.setdefault("image_source", "upload")
                    ok += 1
                continue
            if job.cancel.is_set():
                break
            try:
                resp = await client.page.request.get(url, timeout=20_000)
                if not resp.ok:
                    continue
                body = await resp.body()
                if not body or len(body) < 1024:
                    continue
                ctype = (resp.headers or {}).get("content-type", "")
                ext = ".png" if "png" in ctype else (".webp" if "webp" in ctype else ".jpg")
                name = "%s_%d%s" % (sid, i, ext)
                (picks_store.IMG_DIR / name).write_bytes(body)
                it["image"] = name
                ok += 1
            except Exception:
                continue
        job.log("  商品图存下 %d 张" % ok)
        return items

    # ======================================================================
    # 一键运行：复制链接 → 百应截图 → 豆包生成 → 创作者中心发布
    # ======================================================================
    def start_oneclick(self, req: Dict[str, Any], source: str = "picks") -> Dict[str, Any]:
        """
        点商品卡片的「一键运行」走这里。

        实现方式是**把已有的三个任务串起来**（百应截图 → 豆包生成 → 发布），
        而不是另写一套 —— 那三条路都已经跑通且有自检，复用最稳。
        """
        from core import picks as picks_store

        pick_id = (req.get("pick_id") or "").strip()
        item = picks_store.find_item(pick_id)
        if not item:
            raise ValueError("找不到这个商品（可能那批结果已经被清理了）")
        job = self._new_job(kind="oneclick", nickname="一键运行：%s" % (item.get("title") or "")[:12])
        job.source = source
        job.set(status="pending", progress=0, message="等待开始")
        job.log("商品：%s" % item.get("title"))
        job.log("链接：%s" % item.get("url"))
        self.runner.submit_task(self._run_oneclick(job, item, dict(req or {})), job.id)
        return job.to_dict()


    async def _close_windows_except(self, keep=None, log=None,
                                    note: str = "",
                                    exclude_jobs=(), owned=None) -> None:
        """
        关掉多余窗口（安全版）。

        ★ 2026-10-29 用户反馈：一组打开创作者中心时，把另一组正在豆包生成
          视频的窗口也关掉了，导致那组失败。所以这里**只关本任务自己打开的窗口**，
          别的任务正在用的窗口一律跳过。
        """
        try:
            await self.browsers.close_others(keep=list(keep or []),
                                             owned=list(owned or []),
                                             log=log)
        except Exception as exc:
            try:
                if log is not None:
                    log("  （关窗口时出错，已忽略：%s）" % str(exc)[:50])
            except Exception:
                pass

    async def _wait_sub(self, sub_id: str, job: Job, base: int, span: int,
                        label: str, stall_limit: float = 0.0) -> Optional[Job]:
        """
        等一个子任务跑完，顺便把它的进度映射到本任务的进度条上。

        stall_limit>0：子任务连续这么多秒**没有任何新日志/进度变化**就报错，
        避免"启动独立窗口…"之后无声卡死（用户反馈：豆包生成完却不发布）。
        """
        seen = 0          # 已经搬过多少条（只搬新增的，避免一秒刷一遍）
        _last_change = time.time()
        _last_seen_n = 0
        _last_prog = -1
        while True:
            if job.cancel.is_set():
                try:
                    self._jobs[sub_id].cancel.set()
                except Exception:
                    pass
                raise Stopped()
            sub = self._jobs.get(sub_id)
            if sub is None:
                return None
            # 把子任务**新增**的日志搬到本任务里（时间线才对得上）
            logs = list(sub.logs)
            for rec in logs[seen:]:
                msg = rec.get("msg") if isinstance(rec, dict) else str(rec)
                if msg:
                    job.log("  [%s] %s" % (label, msg))
            seen = len(logs)
            if sub.status in ("success", "failed", "stopped"):
                if sub.status != "success":
                    raise RuntimeError("%s 没成功：%s" % (label, sub.message or sub.status))
                return sub
            # ---- 卡住检测 ----
            _now = time.time()
            _prog = int(sub.progress or 0)
            if seen != _last_seen_n or _prog != _last_prog:
                _last_change = _now
                _last_seen_n = seen
                _last_prog = _prog
            elif stall_limit and (_now - _last_change) > stall_limit:
                job.log("  ⏱「%s」已经 %.0f 秒没有任何进展 —— 判定卡住，"
                        "放弃这一条，继续后面的"
                        % (label, _now - _last_change))
                try:
                    self._jobs[sub_id].cancel.set()
                except Exception:
                    pass
                raise RuntimeError("%s 卡住超过 %.0f 秒（无任何进展）"
                                   % (label, stall_limit))
            job.set(progress=min(98, base + int((sub.progress or 0) * span / 100)))
            await asyncio.sleep(1.0)

    def _picks_image_for(self, url: str) -> str:
        """
        按链接在**选品库**里找到那个商品，返回它主图的本地路径。

        用户选择（方案 A）：一键发布的第 2 张图（商品图）直接用选品主图，
        不再去百应页面截图 —— 因为截出来的是另一张图，甚至可能是二维码。

        匹配规则：传入的链接等于选品商品里的 url（haohuo）或 url_pipeline（百应）。
        """
        u = (url or '').strip()
        if not u:
            return ''
        try:
            from core import picks as picks_store
        except Exception:
            return ''
        try:
            # ⚠ list_sets 返回的是摘要，不含 items —— 必须再 get(id) 取完整数据
            brief = picks_store.list_sets(limit=40) or []
        except Exception:
            return ''
        sets = []
        for b in brief:
            sid = b.get('id') or ''
            if not sid:
                continue
            try:
                full = picks_store.get(sid)
            except Exception:
                full = None
            if full:
                sets.append(full)
        for st in sets:
            for it in (st.get('items') or []):
                u1 = (it.get('url') or '').strip()
                u2 = (it.get('url_pipeline') or '').strip()
                if not ((u1 and u1 == u) or (u2 and u2 == u)):
                    continue
                # 找到商品了 -> 看它的图
                for key in ('image', 'image_file', 'image_url'):
                    nm = str(it.get(key) or '').strip()
                    if not nm:
                        continue
                    nm = nm.split('/')[-1]
                    cand = config.UPLOAD_DIR / nm
                    if cand.is_file():
                        return str(cand)
                    cand2 = config.DATA_DIR / 'picks' / 'img' / nm
                    if cand2.is_file():
                        return str(cand2)
                return ''
        return ''

    async def _pipeline_core(self, job: Job, req: Dict[str, Any]) -> None:
        """
        一键成片的**公共链路**（「选品」页的一键运行 和 「一键成片」页 共用）：

          ① 用百应账号按商品链接截 1 张图
          ② 把图 + 提示词交给豆包账号生成视频
          ③ 下载后由发布账号发布作品（可选挂购物车）

        抽成一个函数的原因：这两处只是"账号从哪来"不同（一个来自选品结果、
        一个由用户在界面上显式选），链路本身完全一样 —— 分开写迟早会不一致。
        """
        job.set(status="running", progress=2)
        url = (req.get("url") or "").strip()
        only_shot = bool(req.get("only_shot"))
        cart_on = bool(req.get("cart"))
        # 背景音乐（三种：用热门 / 搜关键词 / 上传本地文件）
        music_hot = bool(req.get("music_hot"))
        music = (req.get("music") or "").strip()
        music_file = (req.get("music_file") or "").strip()
        # 用户要求：每组可以传两张图 —— 脸的图 + 背景图，
        # 加上从链接截的商品图，一次向豆包发三张
        face_image = (req.get("face_image") or "").strip()
        bg_image = (req.get("bg_image") or "").strip()
        doubao_prompt = (req.get("prompt") or "").strip() or config.ONECLICK_DOUBAO_PROMPT

        # ★★ 2026-11-09（用户明确要求）：
        #   **不再往提示词里自动加任何句子**（以前那三类"用第 N 张图"的说明
        #    全部去掉）。只发用户自己填的提示词，原样发送。
        _face_on = bool((req.get("face_image") or "").strip())
        _bg_on = bool((req.get("bg_image") or "").strip())
        _n_img = 1 + int(_face_on) + int(_bg_on)
        job.log("  提示词按你写的原样发送（%d 张图，不会自动加任何说明句）" % _n_img)
        buyin_acc = (req.get("buyin_account_id") or "").strip()
        doubao_acc = (req.get("doubao_account_id") or "").strip()
        pub_ids = [x for x in (req.get("publish_account_ids") or []) if x]

        title = (req.get("title") or "").strip()
        caption = (req.get("caption") or "").strip()
        # ★ 「输入作品简介文案」勾了就从文案库随机抽一条
        if not caption and req.get("use_desc"):
            try:
                caption = self._fangpin_caption()
                if caption:
                    job.log("  作品简介（随机抽取）：%s" % caption[:60])
                else:
                    job.log("  ⚠ 文案库是空的（data/仿品文案.txt），这次只发标签")
            except Exception:
                caption = ""
        tags = list(req.get("tags") or [])
        image = ""
        try:
            # ---------- ① 商品图 ----------
            #
            # ★ 用户选择（方案 A）：**优先用选品库里那张商品主图**，
            #   不再去百应页面截图。原因：
            #     · 截出来的是"百应页面当前显示的那张"，和选品页显示的**不是同一张**
            #       （用户反馈：选品页一个图、一键发布截到另一个图）
            #     · haohuo 链接用百应账号打开会跳扫码登录页，截出来是二维码
            #     · 选品已经有高清主图了，没必要再截一次
            #
            #   注意：这不影响用户上传的两张图 ——
            #     第 1 张 = 脸的图（用户上传）
            #     第 2 张 = 商品图（这里是自动的，就是本函数处理的那张）
            #     第 3 张 = 背景图（用户上传）
            _picked_img = (req.get("product_image") or "").strip()
            if _picked_img and not os.path.isfile(_picked_img):
                # 给的是文件名（在 uploads 里）就拼成全路径
                try:
                    cand = config.UPLOAD_DIR / os.path.basename(_picked_img)
                    if cand.is_file():
                        _picked_img = str(cand)
                    else:
                        _picked_img = ""
                except Exception:
                    _picked_img = ""
            if _picked_img:
                job.log("【1/3】用批量选品抓到的那张商品图（和选品页同一张）")
            else:
                try:
                    _picked_img = self._picks_image_for(url)
                except Exception:
                    _picked_img = ""
                # ★ 快车道：一键发布没有现成图时，先按商品 id 直连取一次
                #   （仿品之所以快就是因为图是直接给的；
                #     不加速的话这里要开百应浏览器截图，几十秒）
                if not _picked_img:
                    try:
                        _picked_img = self._fast_product_image(url)
                        if _picked_img:
                            job.log("  商品图已快速取到（缓存/直连，跳过百应截图）")
                    except Exception:
                        _picked_img = ""

            if _picked_img:
                job.log("【1/3】直接用选品里的商品主图（和选品页同一张）")
                image = _picked_img
                job.log("  商品图：%s" % os.path.basename(image))
                try:
                    job.set(progress=30)
                except Exception:
                    pass
                if only_shot:
                    job.result = {"images": [{"path": image}],
                                  "paths": [image], "only_shot": True}
                    job.set(status="success", progress=100,
                            message="已用选品主图：%s" % os.path.basename(image))
                    return
            else:
                # ★ 用户要求（2026-10-29）：选品车已经截过图，就**不要再进百应重截**
                if req.get("skip_buyin_shot"):
                    job.log("【1/3】这次没有商品图，但**不重新进百应截图**")
                    _quick = ""
                    try:
                        _quick = self._fast_product_image(url)
                    except Exception:
                        _quick = ""
                    if not _quick:
                        raise SkipWork("没有商品图（选品车那张丢失了），跳过这个商品")
                    image = _quick
                    job.log("  商品图已快速取到：%s" % os.path.basename(image))
                else:
                    job.log("【1/3】选品里没找到这个链接，改用百应截图…")
                    sub = self.start_product(
                        {"url": url, "account_id": buyin_acc,
                         "images_per_product": 1},
                        source="pipeline")
                    # start_* 返回的是 job.to_dict()，字段名是 id 不是 job_id
                    sub_id = sub.get("id") or sub.get("job_id") or ""
                    if not sub_id:
                        raise RuntimeError("截图任务没提交成功（返回里没有 id）")
                    done = await self._wait_sub(sub_id, job, 2, 38, "截图")
                    res = (done.result or {}) if done else {}
                    files = res.get("files") or []
                    if not files:
                        prod = res.get("product") or {}
                        files = prod.get("files") or []
                    if not files:
                        raise RuntimeError("百应没截到图（看上面的日志）")
                    image = self._first_file_path(files)
                    if not image:
                        raise RuntimeError("百应返回的图里没有可用路径（看上面的日志）")
                    job.log("  截图完成：%s" % os.path.basename(image))
            if only_shot:
                job.result = {"images": locals().get("files") or [], "paths": [image],
                              "only_shot": True}
                job.set(status="success", progress=100,
                        message="已截图：%s" % os.path.basename(image))
                return

            # ---------- ①.5 关掉抖音侧窗口，再开豆包 ----------
            # 用户反馈（原话）：「打开豆包页面之前并没有关闭抖音页面，请关闭。」
            # 所以这里先把抓商品用的那个窗口关掉，免得同时开一堆。
            try:
                if buyin_acc:
                    await self.browsers.close_context(buyin_acc, force=True)
                    job.log("  已关掉抖音侧窗口（抓完商品了）")
            except Exception:
                pass
            try:
                _fp_dy = (req.get("douyin_web_account_id") or "").strip()
                # ★ 仿品要**反复用同一个抖音号窗口**打开下一个作品，
                #   所以它传 keep_douyin_window=True，这里就不关。
                #   （用户反馈：仿品发了 1 个就停了，日志写
                #     "Target page, context or browser has been closed"，
                #     就是这个关闭动作干掉了还要用的窗口）
                # ★ 用户要求（2026-10-28）：**打开豆包后要把这个分组的抖音窗口关掉**，
                #   一个作品一个作品地开，不要同时挂着一堆窗口。
                #   （每个作品开始时都会重新打开抖音窗口，所以关掉是安全的）
                if _fp_dy:
                    await self.browsers.close_context(_fp_dy)
                    job.log("  已关掉抖音号窗口（接下来用豆包）")
            except Exception:
                pass

            # ★ 用户要求：开豆包之前把抖音/百应等窗口全部关掉
            await self._close_windows_except(
                keep=[doubao_acc], log=job.log,
                owned=[buyin_acc, _fp_dy],         # 只关本次用过的百应/抖音窗口
                note="（没有需要关的窗口）",
                exclude_jobs=[getattr(job, "id", "")])
            # ---------- ② 豆包生成视频 ----------
            job.log("【2/3】用豆包账号生成视频…")
            job.log("  提示词：%s" % doubao_prompt)
            job.log("  提示词按你写的原样发送")
            # ★ 2026-11-09（用户要求）：勾了「额外截图」→ 回百应抓 4 张，
            #   额外用**第 3、4 张**；百应号固定用选品车页面选的大百应号。
            _extra_imgs = []
            if req.get("extra_shots") or req.get("extra_all_images"):
                try:
                    _xacc = (str(req.get("extra_buyin_account_id") or "").strip()
                             or buyin_acc)
                    job.log("  勾了「%s」：用大百应号「%s」回百应抓图…"
                            % ("全部商品图" if req.get("extra_all_images") else "额外截图",
                               _xacc or "默认"))
                    _all_img = bool(req.get("extra_all_images"))
                    sub_x = self.start_product(
                        {"url": url, "account_id": _xacc,
                         "images_per_product": (20 if _all_img else 4)},
                        source="pipeline")
                    _xid = sub_x.get("id") or sub_x.get("job_id") or ""
                    _paths = []
                    if _xid:
                        _done_x = await self._wait_sub(_xid, job, 30, 40, "额外截图")
                        _files_x = ((_done_x.result or {}) if _done_x else {}).get("files") or []
                        for _fx in _files_x:
                            if isinstance(_fx, dict):
                                _f = str(_fx.get("path") or "").strip()
                                if not (_f and os.path.isfile(_f)):
                                    _nm = str(_fx.get("name") or "").strip()
                                    if _nm:
                                        _c2 = config.UPLOAD_DIR / os.path.basename(_nm)
                                        _f = str(_c2) if _c2.is_file() else ""
                            else:
                                _f = str(_fx or "").strip()
                                if _f and not os.path.isfile(_f):
                                    _c2 = config.UPLOAD_DIR / os.path.basename(_f)
                                    _f = str(_c2) if _c2.is_file() else ""
                            if _f and os.path.isfile(_f):
                                _paths.append(_f)

                    if bool(req.get("extra_all_images")):
                        # ★ 勾了「截取全部商品图」→ 这个商品的图全用上
                        _pick = list(_paths)
                        job.log("  勾了「全部商品图」：这次用该商品全部 %d 张图"
                                % len(_pick))
                    else:
                        # 取「第 3、4 张」：索引 2,3；不足 4 张就退回最后两张
                        _pick = _paths[2:4]
                        if len(_pick) < 2 and len(_paths) >= 2:
                            _pick = _paths[-2:]
                    job.log("  百应这次拿到 %d 张图，按第 3、4 张取：%s"
                            % (len(_paths),
                               "、".join(os.path.basename(x) for x in _pick) or "（无）"))
                    for _f in _pick:
                        if os.path.basename(_f) == os.path.basename(image or ""):
                            continue
                        if _f in _extra_imgs:
                            continue
                        _extra_imgs.append(_f)
                    if _extra_imgs:
                        job.log("  ✅ 额外用 %d 张：%s"
                                % (len(_extra_imgs),
                                   "、".join(os.path.basename(x) for x in _extra_imgs)))
                    else:
                        job.log("  ⚠ 没截到额外图片（百应图不够 3 张），这次仍按原图数量上传")
                except Exception as _xe:
                    job.log("  ⚠ 额外截图失败（继续用原图）：%s" % str(_xe)[:60])

            _three = []
            if face_image:
                _three.append("脸(%s)" % Path(face_image).name)
            _three.append("商品(%s)" % Path(image).name)
            for _x in _extra_imgs:
                _three.append("商品图2(%s)" % Path(_x).name)
            if bg_image:
                _three.append("背景(%s)" % Path(bg_image).name)
            job.log("  一次发 %d 张图：%s" % (len(_three), " + ".join(_three)))

            # 提示词：额外图也参与（只在真的截到的时候加）
            if _extra_imgs:
                _n_extra = len(_extra_imgs)
                _idx2 = 1 + (1 if face_image else 0) + 1   # 商品图之后
                job.log("  额外截到 %d 张商品图（按用户要求不加任何提示词）"
                        % len(_extra_imgs))
            # ★ 2026-10-29：把「豆包生成秒数」真的传给豆包（以前这里漏了，
            #   所以界面上填了 8 秒也不生效）
            try:
                _vsec = float(req.get("video_seconds") or 0)
            except Exception:
                _vsec = 0.0
            if _vsec:
                job.log("  要求豆包生成 %.0f 秒的视频" % _vsec)
            sub2 = self.start_doubao_video(
                {"images": [x for x in ([face_image] + [image] + _extra_imgs
                                        + [bg_image]) if x],
                 "prompt": doubao_prompt, "account_id": doubao_acc,
                 "video_seconds": _vsec,
                 # ★ 选品车：勾了「视频生成」才先点它，否则直接上传
                 "video_generate_first": bool(req.get("video_generate_first", False)),
                 # ★ 勾了「裁剪去水印」才让豆包保存时裁
                 "crop_watermark": bool(req.get("wm_crop", False))},
                source="pipeline")
            sub2_id = sub2.get("id") or sub2.get("job_id") or ""
            if not sub2_id:
                raise RuntimeError("豆包任务没提交成功（返回里没有 id）")
            done2 = await self._wait_sub(sub2_id, job, 40, 42, "豆包")
            # ★ 用户要求：豆包说「今日视频生成免费额度已用完」时，
            #   立刻停掉这一组，并把该豆包号今天的额度记满（不再重试）。
            try:
                _msg2 = "%s %s" % (
                    getattr(done2, "message", "") or "",
                    getattr(done2, "status", "") or "")
                _quota_hit = any(x in _msg2 for x in
                                 ("额度", "免费次数", "次数用完", "订阅"))
                if _quota_hit and _msg2.strip():
                    from core import doubaoquota as _dq2
                    try:
                        _dq2.mark_full(doubao_acc)
                    except Exception:
                        pass
                    job.log("⛔ 豆包额度已用尽（%s）" % _msg2[:60])
                    job.log("   已把「%s」今天的额度记满；这一组停止"
                            % (doubao_acc or "豆包号"))
                    raise DoubaoQuotaExceeded(_msg2[:80])
            except DoubaoQuotaExceeded:
                raise
            except Exception:
                pass
            info = (done2.result or {}) if done2 else {}
            video = info.get("path") or info.get("file") or ""
            if not video:
                raise RuntimeError("豆包没返回视频路径（看上面的日志）")
            job.log("  视频已入库：%s" % os.path.basename(video))

            # ★ 用户要求（2026-10-30）：**豆包出片并保存之后**，再去抖音打开目标号作品截音频
            _opt_audio = str(req.get("opt_audio") or "").strip()
            _tgt = str(req.get("target_douyin") or "").strip()

            # ★ 2026-11-10：没选抖音号、但填了「口播文案」→ 用 TTS 合成语音
            _tts_text = str(req.get("tts_text") or "").strip()
            _tts_ok = bool(req.get("tts_use"))
            if not _tts_ok and _tts_text:
                # 兼容一键成片等入口：没有分组抖音号也可用
                _tts_ok = not str(req.get("douyin_web_account_id") or "").strip()
            if (not _opt_audio) and _tts_text and _tts_ok:
                try:
                    from core import tts as _tts
                    _st = store.load_settings() or {}
                    if _st.get("tts_enabled") or getattr(config, "TTS_ENABLED", False):
                        job.log("  分组没选抖音号 → 用「口播文案」合成语音…")
                        _tp = await _tts.synthesize(
                            _tts_text,
                            api_key=str(_st.get("tts_api_key") or ""),
                            voice=str(_st.get("tts_voice") or ""),
                            language=str(_st.get("tts_language") or ""),
                            rate=float(_st.get("tts_rate") or 1.0),
                            target_seconds=float(_st.get("tts_seconds") or 0),
                            log=job.log)
                        _opt_audio = str(_tp)
                        # ★ 用户要求：**视频变速适配语音**（成品时长 = 语音时长）
                        try:
                            _adur = float(_vo_probe_duration(_tp))
                            if _adur > 0.5:
                                req["_tts_audio_seconds"] = _adur
                                job.log("  语音时长 %.2f 秒 → 视频会变速适配它" % _adur)
                        except Exception:
                            pass
                        job.log("  🎵 已用口播文案生成语音，接着融合")
                    else:
                        job.log("  （语音合成没启用：设置页 → 口播语音 里打开）")
                except Exception as _te:
                    job.log("  ⚠ 口播语音合成失败：%s" % str(_te)[:90])
                    if bool(getattr(config, "TTS_FAIL_FALLBACK", True)):
                        job.log("  → 按设置退回豆包原声，这条照常发布")
                    else:
                        raise
            if (not _opt_audio) and _tgt and not (req.get("opt_link") or "").strip():
                try:
                    _tidx = int(req.get("target_audio_idx") or 0)
                except Exception:
                    _tidx = 0
                try:
                    _aud2 = await self._target_audio_for_item(
                        job, _tgt, str(req.get("target_dy_acc") or ""), _tidx)
                    if _aud2:
                        _opt_audio = str(_aud2)
                        job.log("  🎵 已截好目标号第 %d 个作品的音频，接着融合"
                                % (_tidx + 1))
                except Exception as _te:
                    job.log("  ⚠ 截目标号音频失败（用原声继续）：%s" % str(_te)[:80])

            # ---------- ②.4 可选：FFmpeg 优化（代替剪映那套手工流程）----------
            #
            # 用户确认的规则：
            #   · 弹窗里填**抖音音频链接**，用 yt-dlp 下音频
            #   · 视频**变速去适配音频时长**（以音频为准，音频不动、不变调）
            #   · **原视频静音**，只留音频的声音
            #   · 导出 1080P / 60fps
            #   · 优化失败就**整条作品跳过**（用户选的是 a，不发没优化的）
            # ★ 需求1（2026-10-26 用户确认）：
            #   **彻底不再用抖音发布页的「定时发布」**。
            #   schedule_hours 现在由仿品循环自己"等"（组内间隔），
            #   所以这里一律不传给发布步骤。
            _sched_at = ""
            _legacy_sched_at = (req.get("schedule_at") or "").strip()
            if False:      # ← 需求1：整块停用（不再算定时时间）
                try:
                    _sh = float(req.get("schedule_hours") or 0)
                except Exception:
                    _sh = 0.0
                if _sh > 0:
                    import datetime as _dt
                    _now = _dt.datetime.now()
                    _t = _now + _dt.timedelta(hours=_sh)
                    # ★ 用户要求（选 b）：+N 小时后**向上取整到整点**
                    #   例：现在 15:44 填 1 小时 -> 16:44 -> 取整 17:00
                    if _t.minute or _t.second or _t.microsecond:
                        _t = (_t.replace(minute=0, second=0, microsecond=0)
                              + _dt.timedelta(hours=1))
                    # ★ 用户要求：不够 2 小时就按**平台最低 2 小时**（取整到整点）
                    _min_h = float(getattr(config, "SCHEDULE_MIN_HOURS", 2) or 2)
                    if (_t - _now).total_seconds() < _min_h * 3600 - 1:
                        _t = _now + _dt.timedelta(hours=_min_h)
                        if _t.minute or _t.second or _t.microsecond:
                            _t = (_t.replace(minute=0, second=0, microsecond=0)
                                  + _dt.timedelta(hours=1))
                    # 上限 14 天（平台限制），超了就压到上限
                    _max_d = float(getattr(config, "SCHEDULE_MAX_DAYS", 14) or 14)
                    if (_t - _now).days >= _max_d:
                        _t = _now + _dt.timedelta(days=_max_d - 1)
                        _t = _t.replace(minute=0, second=0, microsecond=0)
                    _sched_at = _t.strftime("%Y-%m-%d %H:%M")
                    _gap = (_t - _now).total_seconds() / 3600.0
                    job.log("  这条作品将定时发布：%s（%.1f 小时后，已向上取整到整点）"
                            % (_sched_at, _gap))
            if _legacy_sched_at:
                job.log("  ⚠ 收到旧的定时时间 %s，但需求1 已改为组内间隔，这次忽略"
                        % _legacy_sched_at)

            _opt_link = (req.get("opt_link") or "").strip()
            # ★ 2026-10-30：没勾「指定成品时长」时，用「豆包秒数」当目标，
            #   否则音频融合会按音频长度出片（用户遇到 8 秒变 7 秒）
            try:
                _vsec_pre = float(req.get("video_seconds") or 0)
            except Exception:
                _vsec_pre = 0.0
            # 目标时长（秒）：0 = 按音频时长（老行为）
            try:
                _opt_target = float(req.get("opt_target_seconds") or 0)
            except Exception:
                _opt_target = 0.0
            if _opt_link and req.get("opt_from_source"):
                job.log("  没填音频链接 → 用**原作品视频的声音**做音频")
            _target_eff = _opt_target or _vsec_pre
            if not _opt_target and _vsec_pre:
                job.log("  没勾成品时长 → 按「豆包秒数」%.0f 秒作为目标" % _vsec_pre)
            if _target_eff:
                job.log("  目标时长模式：成品 %.1f 秒（视频前 %.0f 秒不变速，"
                        "音频只取 %.1f 秒）"
                        % (_opt_target,
                           float(getattr(config, "FFMPEG_KEEP_ORIGINAL_SECONDS", 3)),
                           _opt_target))
            if _opt_audio and Path(_opt_audio).is_file() and not _opt_link:
                job.log("【2.4】用目标号作品里截出的音频：%s"
                        % Path(_opt_audio).name)
                _opt_link = "__local_audio__"
            # ★ 2026-11-11：口播音频只贴音轨（视频时长/画面都不动），
            #   绝不能掉进下面"下载音频/yt-dlp"的分支（那条路是给抖音链接用的）
            if (req.get("_tts_audio_seconds") and _opt_audio
                    and Path(_opt_audio).is_file()):
                job.log("【2.4】口播音频：只贴音轨，不动视频画面与时长")
                try:
                    from core import videoopt as _vo2
                    _newv = await asyncio.wait_for(
                        asyncio.to_thread(
                            _vo2.attach_audio, Path(video), Path(_opt_audio), None,
                            bool(req.get("keep_original_audio")), job.log),
                        timeout=float(getattr(config, "FFMPEG_OPT_TIMEOUT", 300)))
                    video = str(_newv)
                    job.log("  成片音轨已换成口播：%s" % os.path.basename(video))
                    _opt_link = ""
                except Exception as _te:
                    job.log("  ⚠ 口播贴音轨失败：%s" % str(_te)[:120])
                    raise SkipWork("口播贴音轨失败：%s" % str(_te)[:80])

            if _opt_link:
                job.log("【2.4】FFmpeg 优化：下载音频 -> 视频变速适配 -> 1080P/60fps")
                try:
                    from core import videoopt as _vo

                    # 用「抖音号」账号的登录 cookie 去下音频（抖音必须带 cookie）
                    _opt_acc = (req.get("douyin_web_account_id")
                                or (pub_ids[0] if pub_ids else ""))
                    # ★ 新版 Chrome 的 cookie 是加密的，yt-dlp 的
                    #   cookiesfrombrowser 读不出来（实测报 Fresh cookies）。
                    #   这里改用**项目自己的浏览器**导出 Netscape cookies.txt，
                    #   因为 Playwright 手里就是解密后的 cookie。
                    _new = None
                    _errs = []
                    # ---- 路线 A（首选）：用项目自己的浏览器取音频 ----
                    #   抖音对 yt-dlp 要"Fresh cookies"，实测导出 cookie 也过不去；
                    #   而我们自己的浏览器本来就是登录态，最可靠。
                    if _opt_acc:
                        _reuse = False
                        try:
                            # ★ 复用它自己的窗口（本组正在用这个号），不再抢账号锁
                            _ctx2 = getattr(self.browsers, "_contexts", {}).get(_opt_acc)
                            if _ctx2 is not None:
                                _pages = [q for q in _ctx2.pages if not q.is_closed()]
                                if _pages:
                                    _page2 = _pages[0]
                                    _reuse = True
                                    job.log("  复用当前抖音号窗口取音频（不新开窗口）")
                        except Exception:
                            _reuse = False
                        try:
                            if _opt_audio and Path(_opt_audio).is_file():
                                _aud = Path(_opt_audio)
                                job.log("  用已截好的音频：%s" % _aud.name)
                                if req.get("_tts_audio_seconds"):
                                    # ★ 口播：只换/混音轨，视频画面与时长一律不动
                                    _new = await asyncio.wait_for(
                                        asyncio.to_thread(
                                            _vo.attach_audio, Path(video), _aud,
                                            keep_original=bool(
                                                req.get("keep_original_audio")),
                                            log=job.log),
                                        timeout=float(getattr(config,
                                                              "FFMPEG_OPT_TIMEOUT", 300)))
                                    job.log("  已贴入口播音轨：视频时长保持不变")
                                    raise _SkipAudioFetch()
                                _new = await asyncio.wait_for(
                                    asyncio.to_thread(
                                        _vo.optimize, Path(video), _aud,
                                        target_seconds=_target_eff,
                                        keep_original=bool(req.get("keep_original_audio")),
                                        log=job.log),
                                    timeout=float(getattr(config,
                                                          "FFMPEG_OPT_TIMEOUT", 300)))
                                raise _SkipAudioFetch()
                            if not _reuse:
                                _ctx2 = _page2 = None
                                for _attempt in (1, 2):
                                    try:
                                        _ctx2, _page2 = await asyncio.wait_for(
                                            self.browsers.open_context(_opt_acc),
                                            timeout=45)
                                        break
                                    except Exception as _oe:
                                        job.log("  ⚠ 打开抖音号窗口失败（第 %d 次）：%s"
                                                % (_attempt, str(_oe)[:70]))
                                        try:
                                            await self.browsers.close_context(_opt_acc)
                                        except Exception:
                                            pass
                                        if _attempt == 1:
                                            job.log("  → 关掉窗口，重新打开再取一次…")
                                            await asyncio.sleep(2.0)
                                        else:
                                            raise SkipWork("浏览器打不开，跳过优化")
                            _aud = await asyncio.wait_for(
                                _vo.extract_audio_via_browser(
                                    _page2, _ctx2, _opt_link, log=job.log),
                                timeout=float(getattr(config,
                                                      "FFMPEG_AUDIO_TIMEOUT", 180)))
                            _new = await asyncio.wait_for(
                                asyncio.to_thread(
                                    _vo.optimize, Path(video), _aud,
                                    target_seconds=_target_eff, log=job.log),
                                timeout=float(getattr(config,
                                                      "FFMPEG_OPT_TIMEOUT", 300)))
                        except _SkipAudioFetch:
                            pass
                        except SkipWork:
                            raise
                        except asyncio.TimeoutError:
                            _errs.append("取音频/转码超时")
                            job.log("  ⚠ FFmpeg 优化超时（>%d 秒），跳过优化"
                                    % int(getattr(config, "FFMPEG_OPT_TIMEOUT", 300)))
                        except Exception as _ce:
                            _errs.append("浏览器取音频失败：%s" % str(_ce)[:120])
                            job.log("  ⚠ %s" % _errs[-1])
                        finally:
                            if not _reuse:
                                try:
                                    await self.browsers.close_context(_opt_acc)
                                except Exception:
                                    pass
                    # ---- 路线 B（兜底）：yt-dlp ----
                    if _new is None:
                        try:
                            _ckfile = ""
                            if _opt_acc:
                                try:
                                    _ctx3, _pg3 = await self.browsers.open_context(
                                        _opt_acc)
                                    _cks = await _ctx3.cookies()
                                    _cf = config.DATA_DIR / "tmp" / "yt_cookies.txt"
                                    if _vo.write_netscape_cookies(_cks, _cf):
                                        _ckfile = str(_cf)
                                except Exception:
                                    pass
                            _new = _vo.optimize_from_link(
                                Path(video), _opt_link, log=job.log,
                                account_id=_opt_acc, cookiefile=_ckfile)
                        except Exception as _ce2:
                            _errs.append("yt-dlp 失败：%s" % str(_ce2)[:120])
                            job.log("  ⚠ %s" % _errs[-1])
                    if _new is None:
                        # ★ 修：原来写的是裸 VideoOptError，而它**没有导入**
                        #   -> 直接 NameError，把整个作品搞挂。
                        raise _vo.VideoOptError(
                            "两种方式都失败 -> " + " | ".join(_errs))
                    video = str(_new)
                    job.log("  用优化后的视频发布：%s" % os.path.basename(video))
                except Exception as exc:
                    job.log("  ❌ FFmpeg 优化失败：%s" % str(exc)[:120])
                    if req.get("opt_from_source"):
                        # ★ 音频是"原作品视频"自动来的，不是用户填的链接 ——
                        #   这种情况失败**不该让整个作品作废**，
                        #   否则仿品会一个都发不出去。改成：不优化，直接发。
                        job.log("     音频是从原作品自动取的（你没填链接），"
                                "下载失败就**不优化、直接发**这个作品")
                    else:
                        job.log("     按你的设置：这个作品跳过（不发没优化的视频）")
                        raise SkipWork("FFmpeg 优化失败：%s" % str(exc)[:80])

            # ★★★ 发布前最后一道关：**水印 + 时长**都必须达标
            #   用户反馈（多次）：发出去的视频还带「豆包AI生成」、时长也不是指定的。
            #   所以这里统一做，并且**校验**；不达标就不发这条。
            if video and Path(video).is_file():
                try:
                    from core import postproc as _pp
                    _final = await asyncio.to_thread(
                        _pp.finalize_video, Path(video), float(_target_eff),
                        job.log, bool(req.get("wm_crop", False)))
                    if _final and Path(_final).is_file():
                        video = str(_final)
                except Exception as _fe:
                    # ★ 用户要求（2026-10-29 晚）：必须是「指定秒数 + 无水印」才发布
                    job.log("  ⛔ 发布前检查没通过：%s" % str(_fe)[:140])
                    raise SkipWork("水印/时长没达标，这条不发：%s" % str(_fe)[:80])

            # ---------- ②.4 视频模板合成（把成片嵌进模板中央） ----------
            _tpl = str(req.get("template_video") or "").strip()
            if _tpl and video and Path(video).is_file() and Path(_tpl).is_file():
                try:
                    from core import template as _tplmod
                    job.log("【2.5】套用视频模板：%s" % Path(_tpl).name)
                    _holes = getattr(self, "_tpl_holes", None)
                    if _holes is None:
                        _holes = {}
                        self._tpl_holes = _holes
                    # 手动区域优先：分组里填了 "x,y,w,h" 就用它，不再自动识别
                    _manual = str(req.get("template_hole") or "").strip()
                    _hole = None
                    if _manual:
                        try:
                            _parts = [int(float(x)) for x in _manual.replace("，", ",").split(",") if x.strip()]
                            if len(_parts) == 4:
                                _hole = tuple(_parts)  # type: ignore
                                job.log("  用手动模板区域：%s" % (_manual,))
                        except Exception:
                            job.log("  （手动区域格式不对，忽略：%s）" % _manual[:30])
                    if _hole is None:
                        _hole = _holes.get(_tpl)
                    if _hole is None:
                        _hole = await asyncio.to_thread(_tplmod.detect_hole, Path(_tpl), log=job.log)
                        _holes[_tpl] = _hole
                    _dmode = str(req.get("template_dur_mode") or "video").lower()
                    _mixed = config.UPLOAD_DIR / ("tpl_%s.mp4" % time.strftime("%Y%m%d_%H%M%S"))
                    video = str(await asyncio.to_thread(
                        _tplmod.compose, Path(_tpl), Path(video), _mixed,
                        hole=_hole, duration_mode=_dmode, log=job.log))
                    job.log("  模板合成完成：%s" % os.path.basename(video))
                except Exception as _te:
                    job.log("  ⚠ 模板合成失败（发不带模板的成片）：%s" % str(_te)[:140])

            # ---------- ②.5 豆包用完了，关掉它的窗口再开发布 ----------
            # 用户反馈（原话）：「发布创作者中心打开后还是没有关闭豆包窗口」
            # —— 因为之前我把关闭代码放在了 _pipeline_core **外面**，
            #    那时豆包压根还没打开。正确位置就是这里：豆包刚生成完。
            try:
                if doubao_acc:
                    # ★ 先看还有没有别的任务在用这个豆包号（比如另一组正在等生成）
                    _others = []
                    try:
                        for _j in self.running_jobs():
                            if str(getattr(_j, "id", "")) == str(getattr(job, "id", "")):
                                continue
                            _ids = set(getattr(_j, "account_ids", None) or [])
                            _a1 = str(getattr(_j, "account_id", "") or "")
                            if _a1:
                                _ids.add(_a1)
                            if doubao_acc in _ids:
                                _others.append(str(getattr(_j, "id", ""))[:12])
                    except Exception:
                        _others = []
                    if _others:
                        job.log("  豆包窗口还有别的任务在用（%s），先不关它"
                                % ", ".join(_others[:3]))
                    else:
                        # 不用 force：引用计数归零才真的关
                        await self.browsers.close_context(doubao_acc)
                        job.log("  已关掉豆包窗口（视频已保存）")
            except Exception:
                pass

            # ---------- ③ 发布 ----------
            # ★ 速度提示：一键发布带了 music_* 三个参数，仿品没带。
            #   如果都是空的，这里明确清掉，避免发布流程里再去搜音乐/上传音乐。
            if not (music or "").strip() and not (music_file or "").strip() \
                    and not music_hot:
                music = ""
                music_file = ""
                music_hot = False
                job.log("  没配音乐，跳过音乐步骤（省时间）")
            if not pub_ids:
                job.log("【3/3】没选发布账号，跳过发布。视频在素材库里，可以手动发。")
                job.result = {"video": video, "image": image, "published": False}
                job.set(status="success", progress=100,
                        message="视频已生成：%s（没选发布账号，已跳过发布）"
                                % os.path.basename(video))
                return

            # 购物车：用户勾了才挂，挂的时候把商品链接原样带过去。
            # 发布流程内部会检测「添加标签 → 购物车」这一项在不在：
            # 不在（这个号没开通/没权限）就记一条警告、继续发作品，不会中断。
            # ★ 用户要求（2026-11-01）：勾了「人工审核」→ 视频做完就存进审核台，
            #   不打开创作者中心；分组继续做下一个作品。
            # ★ 用户要求（2026-10-29）：发布（打开创作者中心）之前，把豆包等窗口关掉
            await self._close_windows_except(
                keep=list(pub_ids or []), log=job.log,
                owned=[doubao_acc],                # 只关本任务的豆包窗口
                note="（没有多余窗口需要关）",
                exclude_jobs=[getattr(job, "id", "")])
            cart_url = url if cart_on else ""
            if cart_on:
                job.log("【3/3】发布到 %d 个账号（要挂购物车）…" % len(pub_ids))
                job.log("  会先看这个发布号有没有加购物车的权限；"
                        "没有就跳过购物车、只发作品（不影响发布）")
            else:
                job.log("【3/3】发布到 %d 个账号（不挂购物车）…" % len(pub_ids))

            if not title:
                title = (req.get("fallback_title") or "").strip()
            # ★ 2026-10-30：把到底用哪个发布号/哪份浏览器资料打出来
            try:
                from core import store as _st
                for _a in pub_ids:
                    _acc = _st.get_account(_a) or {}
                    job.log("  发布号：%s（%s，资料目录 %s）"
                            % (_acc.get("display_name") or _a, _a[-6:],
                               str(getattr(_acc, "id", _a))[-6:]))
            except Exception:
                pass
            # ★ 2026-10-29：加显式日志，方便判断「卡在哪一步没打开创作者中心」
            job.log("  打开创作者中心并发布（账号 %d 个）…" % len(pub_ids))
            try:
                _open_ctxs = list(getattr(self.browsers, "_contexts", {}).keys())
                job.log("  当前已开窗口：%s"
                        % (", ".join(x[-6:] for x in _open_ctxs) or "（无）"))
            except Exception:
                pass
            if req.get("review_mode"):
                try:
                    from core import review as _rv
                    _acc = {}
                    try:
                        from core import store as _st9
                        _acc = _st9.get_account(pub_ids[0]) or {}
                    except Exception:
                        pass
                    _dur = 0.0
                    try:
                        from core import videoopt as _vo9
                        _dur = _vo9.probe_duration(video)
                    except Exception:
                        pass
                    _item = _rv.add(
                        video,
                        publish_id=pub_ids[0] if pub_ids else "",
                        publish_name=str(_acc.get("display_name") or ""),
                        doubao_name=str((_st9.get_account(
                            req.get("doubao_account_id") or "") or {})
                            .get("display_name") or ""),
                        group_no=int(req.get("group_no") or 0),
                        # ★ 2026-11-17（工作台）：这些字段跟着产物一起进审核台，
                        #   审核台就不用再让人重选文案库/标签库/发布号了
                        preset_id=str(req.get("_preset_id") or ""),
                        preset_name=str(req.get("_preset_name") or ""),
                        caption_lib=str(req.get("caption_lib") or ""),
                        tag_lib=str(req.get("tag_lib") or ""),
                        title=str(title or ""),
                        # ★ 用**最终那条简介**（勾了随机文案时是抽出来的那条）
                        caption=str(caption or title or ""),
                        tags=[str(t) for t in (req.get("tags") or []) if str(t).strip()],
                        cart=(url if cart_on else ""),
                        short_title=(req.get("cart_short_title") or "").strip(),
                        declare_ai=(req.get("declare_ai") is not False),
                        product_url=str(req.get("url") or "").strip(),
                        product_title=str(req.get("product_title") or "").strip(),
                        product_id=str(req.get("product_id") or "").strip(),
                        video_seconds=float(req.get("video_seconds") or 0),
                        duration=_dur,
                    )
                    job.log("【审核台】这条已存进审核台：%s（等人工点发布）"
                            % Path(_item.get("video") or "").name)
                    job.log("  发布号：%s | 时长 %.2f 秒"
                            % (_item.get("publish_name") or _item.get("publish_id"),
                               _dur))
                    job.set(status="success", progress=100,
                            message="已存入审核台")
                    return
                except Exception as _re:
                    job.log("  ⚠ 存审核台失败（改成直接发布）：%s" % str(_re)[:90])


            sub3 = self.start_publish(
                account_ids=pub_ids, files=[video],
                post_type=config.POST_VIDEO,
                title=title[:config.COPY_TITLE_MAX] if title else "",
                caption=caption or title,
                tags=tags, mode=config.MODE_PARALLEL,
                cart=cart_url,
                music=music, music_file=music_file, music_hot=music_hot,
                short_title=(req.get("cart_short_title") or "").strip(),
                # ★ 需求4：每组可以决定要不要做「自主声明」
                declare_ai=(req.get("declare_ai") is not False),
                # ★ 新需求2：定时发布（有间隔就排到 N 小时后）
                schedule_at=_sched_at,
                source="pipeline")
            first = (sub3.get("jobs") or [{}])[0].get("id", "")
            done3 = await self._wait_sub(first, job, 82, 16, "发布",
                                         stall_limit=180)
            # ★ 购物车商品数量已达上限 -> 立刻停掉这一组（不再继续发）
            try:
                _m3 = "%s %s" % (getattr(done3, "message", "") or "",
                                 getattr(done3, "status", "") or "")
                if ("上限" in _m3 or "Lim" in _m3 or "限额" in _m3
                        or "额度已用完" in _m3):
                    from core.errors import CartLimitExceeded as _CLE3
                    job.log("⛔ 购物车商品数量已达上限 —— 这一组停下")
                    raise _CLE3(_m3[:100])
            except Exception as _e3:
                from core.errors import CartLimitExceeded as _CLE4
                if isinstance(_e3, _CLE4):
                    raise

            # 购物车到底挂上没有 —— 发布流程会把结果记在 job.cart_added 上
            # （没开通带货权限时 has_feature=False，那时会跳过购物车但作品照发）
            if not cart_on:
                cart_state = "未挂（没勾）"
            elif done3 is not None and getattr(done3, "cart_added", None) is True:
                cart_state = "已挂上"
            elif done3 is not None and getattr(done3, "cart_added", None) is False:
                cart_state = "没挂上（该账号「添加标签」里没有「购物车」，可能没开通带货权限）"
            else:
                cart_state = "结果未知（看上面的日志）"
            if cart_on:
                job.log("购物车结果：%s" % cart_state)
            job.result = {"video": video, "image": image, "published": True,
                          "cart": cart_state}
            job.set(status="success", progress=100,
                    message="一键成片完成：视频已发布（购物车：%s）" % cart_state)
        except Stopped:
            job.set(status="stopped", message="已停止")
        except Exception as exc:
            job.set(status="failed", message=str(exc)[:180])
            job.log("一键成片失败：%s" % exc)

    # ======================================================================
    # 一键成片（给一个商品链接 + 显式指定三种账号）
    # ======================================================================
    # ---- 仿品：全局「不可发布商品」名单（所有发布号共用）----
    def _fp_block_path(self):
        return config.DATA_DIR / "fangpin_blocked.json"

    def _fp_block_load(self) -> dict:
        import json as _json
        try:
            f = self._fp_block_path()
            if f.is_file():
                d = _json.loads(f.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    return d
        except Exception:
            pass
        return {}

    def _fp_block_save(self, doc: dict) -> None:
        import json as _json
        try:
            f = self._fp_block_path()
            tmp = f.with_suffix(".json.tmp")
            tmp.write_text(_json.dumps(doc, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(str(tmp), str(f))
        except Exception:
            pass

    def _fp_is_blocked(self, product_id: str) -> str:
        """这个商品是不是已经被平台判过「不可推广」。返回原因，没被拦返回空。"""
        if not product_id:
            return ""
        doc = self._fp_block_load()
        v = doc.get(str(product_id))
        if isinstance(v, dict):
            return v.get("reason") or "不可发布"
        return ""

    def _fp_mark_blocked(self, product_id: str, reason: str, title: str = "",
                         image: str = "") -> None:
        """
        把一个商品记进**全局**不可发布名单（所有发布号共用）。

        用户要求：
          「并把这个商品给所有的发布号都记录为不可发布，都跳过」
        """
        if not product_id:
            return
        doc = self._fp_block_load()
        doc[str(product_id)] = {
            "reason": (reason or "不可发布")[:120],
            "title": (title or "")[:80],
            "image": (image or ""),
            "at": time.time(),
        }
        self._fp_block_save(doc)

    # ---- 仿品：已发布过的商品（发布号 x 商品 id），防止重复发同一件 ----
    def _fp_done_path(self):
        return config.DATA_DIR / "fangpin_done.json"

    def _fp_done_load(self) -> dict:
        import json as _json
        try:
            f = self._fp_done_path()
            if f.is_file():
                d = _json.loads(f.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    return d
        except Exception:
            pass
        return {}

    def _fp_done_save(self, doc: dict) -> None:
        import json as _json
        try:
            f = self._fp_done_path()
            tmp = f.with_suffix(".json.tmp")
            tmp.write_text(_json.dumps(doc, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(str(tmp), str(f))
        except Exception:
            pass

    def _fp_done_when(self, publish_id: str, product_id: str) -> str:
        """
        这条「已发过」是什么时候记的（返回 "10-22 08:52"，没记过返回空）。

        ⚠ 上一步加这个方法时**判断条件写错了**（因为前面先插了调用它的代码，
          `"_fp_done_when" not in sj` 因此为 False），所以方法根本没加进去，
          一跑到"已发过就跳过"就报
          `'JobManager' object has no attribute '_fp_done_when'`。
        """
        try:
            import datetime as _dt
            import json as _json

            f = self._fp_done_path()
            if not f.is_file():
                return ""
            doc = _json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                return ""
            meta = doc.get("_meta")
            if not isinstance(meta, dict):
                return ""
            per = meta.get(str(publish_id))
            if not isinstance(per, dict):
                return ""
            ts = per.get(str(product_id))
            if not ts:
                return ""
            return _dt.datetime.fromtimestamp(float(ts)).strftime("%m-%d %H:%M")
        except Exception:
            return ""

    def _fp_is_done(self, publish_id: str, product_id: str) -> bool:
        if not publish_id or not product_id:
            return False
        doc = self._fp_done_load()
        lst = doc.get(publish_id) or []
        if not isinstance(lst, list):
            return False
        return product_id in [str(x) for x in lst]

    def _fp_mark_done(self, publish_id: str, product_id: str) -> None:
        """
        记一条「这个发布号发过这个商品」。

        用户要求：
          「当一个发布号对该目标账号提取过链接的购物车中的商品发布过时，
            下次分组中如果带有这个发布号，就在对目标抖音号的作品中的
            购物车的商品截取时略过这个视频，从下一个该发布账号没有发布过的
            视频中的购物车的商品开始为第一个」
        """
        if not publish_id or not product_id:
            return
        doc = self._fp_done_load()
        lst = doc.get(publish_id) or []
        sid = str(product_id)
        if sid not in [str(x) for x in lst]:
            lst.append(sid)
            doc[publish_id] = lst[-500:]      # 每个号最多记 500 条，别无限长
            # 顺带记下"什么时候记的"，排查"为什么跳过"时有用
            meta = doc.get("_meta")
            if not isinstance(meta, dict):
                meta = {}
            per = meta.get(str(publish_id))
            if not isinstance(per, dict):
                per = {}
            per[sid] = time.time()
            meta[str(publish_id)] = per
            doc["_meta"] = meta
            self._fp_done_save(doc)

    # ---- 仿品：作品简介文案库（data/仿品文案.txt，一行一条）----
    def _fast_product_image(self, url: str):
        """
        按商品链接**快速**取商品图（本地缓存 + 直连下载）。

        为什么需要：用户反馈「仿品比一键发布快很多」。
        原因是仿品的商品图是**直接传进** _pipeline_core 的，一步都不用等；
        而一键发布没有图，会先查选品库、查不到就**开百应浏览器截图**（几十秒）。

        这里给一键发布补一条快车道：
          ① 先从链接里抽出商品 id
          ② 看本地有没有缓存 prod_<id>.jpg/webp（同一件商品再来就直接用）
          ③ 没有就直连抓一次页面，取 og:image / 最大商品图，存成缓存
        失败就返回空，让上层照旧走百应截图（不影响正确性）。
        """
        import re as _re
        import urllib.request as _ur

        u = (url or "").strip()
        if not u:
            return ""
        m = _re.search(r"[?&](?:id|product_id)=(\d{8,})", u)
        if not m:
            return ""
        pid = m.group(1)
        # ② 缓存
        for ext in (".jpg", ".webp", ".png"):
            c = config.UPLOAD_DIR / ("prod_%s%s" % (pid, ext))
            if c.is_file() and c.stat().st_size > 1000:
                return str(c)
        # ③ 直连抓
        try:
            req = _ur.Request(
                "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html"
                "?id=%s&origin_type=pc_buyin_selection_decision" % pid,
                headers={
                    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                                   "Chrome/126.0 Safari/537.36"),
                    "Referer": "https://www.douyin.com/",
                })
            with _ur.urlopen(req, timeout=15) as r:
                html = r.read().decode("utf-8", "replace")
        except Exception:
            return ""
        img = ""
        mm = _re.search(
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\'>]+)', html)
        if mm:
            img = mm.group(1)
        if not img:
            mm = _re.search(r'https://[^"\' ]*ecombdimg\.com[^"\' ]*', html)
            if mm:
                img = mm.group(0)
        if not img:
            return ""
        try:
            req2 = _ur.Request(img, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Referer": "https://www.douyin.com/",
            })
            with _ur.urlopen(req2, timeout=20) as r2:
                blob = r2.read()
            if not blob or len(blob) < 1000:
                return ""
            ext = ".jpg"
            if blob[:4] == b"RIFF":
                ext = ".webp"
            elif blob[:8] == b"\x89PNG\r\n\x1a\n":
                ext = ".png"
            dst = config.UPLOAD_DIR / ("prod_%s%s" % (pid, ext))
            dst.write_bytes(blob)
            return str(dst)
        except Exception:
            return ""

    def _fangpin_caption(self) -> str:
        """从文案库里**随机抽一条**。文件不存在或为空就返回空串。"""
        import random as _random

        try:
            f = config.DATA_DIR / "仿品文案.txt"
            if not f.is_file():
                return ""
            lines = []
            for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                s = ln.strip().lstrip("\ufeff")
                if not s or s.startswith("#"):
                    continue
                lines.append(s)
            if not lines:
                return ""
            return _random.choice(lines)
        except Exception:
            return ""

    # ==================================================================
    # 仿品：用抖音号去搜目标号、进他主页、打开作品、抓购物车商品链接
    # ==================================================================
    def start_fangpin(self, req: Dict[str, Any],
                      source: str = "manual") -> Dict[str, Any]:
        """
        仿品：每组 4 种账号 + 目标抖音号 + 作品个数。

        流程（第 3 步先做到「拿到视频地址」）：
          ① 用【抖音号】打开抖音搜索页，搜目标抖音号
              · 综合找不到 -> 点「用户」，再找不到 -> 综合 -> 用户
              · 全程有滑块验证码就提醒用户滑，给 60 秒，超时就停这个窗口
          ② 进目标主页，记录昵称 + 头像
          ③ 按「作品个数」打开第 1~N 个作品，取每个作品的视频地址
          ④ （第 4 步）解析购物车商品链接 -> 抓商品图 -> 生成 + 发布
        """
        groups = req.get("groups") or []
        if not isinstance(groups, list) or not groups:
            raise ValueError("至少要有一组")
        if len(groups) > 10:
            raise ValueError("一次最多 10 组")

        clean = []
        for gi, g in enumerate(groups, 1):
            if not isinstance(g, dict):
                raise ValueError("第 %d 组格式不对" % gi)
            need = ("publish_account_id", "buyin_account_id",
                    "doubao_account_id", "douyin_account_id")
            for k in need:
                if not (g.get(k) or "").strip():
                    raise ValueError("第 %d 组要选齐四种账号" % gi)
            if not (g.get("target_douyin") or "").strip():
                raise ValueError("第 %d 组要填目标抖音号" % gi)
            try:
                cnt = int(g.get("count") or 1)
            except Exception:
                cnt = 1
            # ★ 从第几个作品开始（用户要求：可以自己填起始序号）
            try:
                st = int(g.get("start") or 1)
            except Exception:
                st = 1
            st = max(1, min(200, st))
            clean.append({
                "start": st,
                "publish_account_id": g["publish_account_id"].strip(),
                "buyin_account_id": g["buyin_account_id"].strip(),
                "doubao_account_id": g["doubao_account_id"].strip(),
                "douyin_account_id": g["douyin_account_id"].strip(),
                "target_douyin": (g.get("target_douyin") or "").strip(),
                "count": max(1, min(5, cnt)),
                "face_image": (g.get("face_image") or "").strip(),
                "bg_image": (g.get("bg_image") or "").strip(),
                "prompt": (g.get("prompt") or "").strip(),
                "tags": [str(t).strip() for t in (g.get("tags") or [])
                         if str(t).strip()],
                "use_desc": bool(g.get("use_desc")),
                "cart": bool(g.get("cart")),
                # ★ 勾了「通过 FFmpeg 优化」就带上抖音音频链接
                "opt_link": (g.get("opt_link") or "").strip(),
                "opt_target_seconds": float(g.get("opt_target_seconds") or 0),
                "video_seconds": float(g.get("video_seconds") or 0),
                "declare_ai": (g.get("declare_ai") is not False),
                # ★ 人工审核（仿品页那个勾选）
                "review_mode": bool(req.get("review_mode")),
                "douyin_web_account_id": (g.get("douyin_web_account_id") or "").strip(),
                # ★ 新需求1/2：start_fangpin 这层白名单也要带上，否则又被丢掉
                "save_caption": bool(g.get("save_caption")),
                "schedule_hours": float(g.get("schedule_hours") or 0),
                # ★ 商品短标题
                "cart_short_title": (g.get("cart_short_title") or "").strip()[:10],
            })

        jobs_out = []
        for gi, g in enumerate(clean, 1):
            job = self._new_job(kind="fangpin",
                                title="仿品 · 第 %d 组（%s）"
                                      % (gi, g["target_douyin"]))
            job.log("仿品 第 %d/%d 组：目标抖音号「%s」，从第 %d 个作品开始，共 %d 个"
                    % (gi, len(clean), g["target_douyin"],
                       g.get("start") or 1, g["count"]))
            self.runner.submit_task(self._run_fangpin(job, {"groups": [g],
                                                       "group_no": gi,
                                                       "group_total": len(clean)}), job.id)
            jobs_out.append(job.to_dict())
        return {"ok": True, "jobs": jobs_out,
                "message": "仿品已开始：%d 组并行运行" % len(jobs_out)}

    async def _run_fangpin(self, job: Job, req: Dict[str, Any]) -> None:
        from core.douyin_web import (DouyinWebCancelled, DouyinWebClient,
                                     DouyinWebError, pick_account)

        groups = req.get("groups") or []
        job.set(status="running", progress=2)
        try:
            for gi, g in enumerate(groups, 1):
                if job.cancel.is_set():
                    raise Stopped()
                job.log("")
                job.log("========== 仿品第 %d 组：目标「%s」 =========="
                        % (gi, g["target_douyin"]))

                acc = pick_account(g["douyin_account_id"])
                ctx, page = await self.browsers.open_context(acc["id"])
                client = DouyinWebClient(page, ctx, job.log, account_id=acc["id"])
                try:
                    await client.ensure_login(cancel=job.cancel,
                                              interactive=False)
                except Exception as exc:
                    job.log("抖音号登录态有问题：%s" % str(exc)[:80])
                    raise DouyinWebError("抖音号没登录，先到设置里登录一下")

                # ---- ① 搜索目标抖音号（综合/用户来回切 + 滑块）----
                job.set(progress=10)
                ok = await client.search_user(g["target_douyin"],
                                              cancel=job.cancel)
                if not ok:
                    job.log("⚠ 没搜到目标抖音号，跳过这一组")
                    continue

                # ---- ② 进主页 + 记录资料 ----
                job.set(progress=22)
                home = await client._find_user_link(g["target_douyin"])
                if home:
                    try:
                        job.log("  进入目标主页，停留 6 秒等头像和作品渲染…")
                        await page.goto(home, wait_until="domcontentloaded",
                                        timeout=60_000)
                        # ★ 用户反馈「作品还没加载出来就说没有作品」——
                        #   停留从 5 秒提到 6 秒，然后 open_work 里还会
                        #   再等最多 15 秒 + 滚动触发懒加载。
                        await asyncio.sleep(6.0)
                    except Exception as exc:
                        job.log("进主页失败：%s" % str(exc)[:70])
                # ★ goto_self=False：**停在这个目标主页上抓**，
                #   绝不能跳到 /user/self（那会抓成自己的号，作品也没了）
                info = await client.capture_profile(download_avatar=True,
                                                    goto_self=False)
                job.log("目标账号：昵称=%s 抖音号=%s"
                        % (info.get("nickname") or "?", 
                           info.get("douyin_id") or "?"))
                # 记到本地，方便下次直接用
                # 记到目标库里（和 /api/fangpin/targets 用同一个文件）
                try:
                    import json as _json
                    db = config.DATA_DIR / "fangpin_targets.json"
                    doc = {}
                    if db.is_file():
                        try:
                            doc = _json.loads(db.read_text(encoding="utf-8"))
                        except Exception:
                            doc = {}
                    if not isinstance(doc, dict):
                        doc = {}
                    doc[g["target_douyin"]] = {
                        "douyin_id": info.get("douyin_id")
                                      or g["target_douyin"],
                        "nickname": info.get("nickname") or "",
                        "avatar": info.get("avatar") or "",
                        "home_url": home or "",
                        "saved_at": time.time(),
                    }
                    tmp = db.with_suffix(".json.tmp")
                    tmp.write_text(_json.dumps(doc, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
                    os.replace(str(tmp), str(db))
                    job.log("  已记录到「目标抖音号库」")
                except Exception as exc:
                    job.log("  记录目标资料失败（不影响继续）：%s" % str(exc)[:60])

                # ---- ③ 逐个作品：取地址 -> 解析购物车商品 -> 抓图 -> 生成+发布 ----
                client._attach_product_capture()      # 先挂上网络监听
                done = 0
                _st = max(1, int(g.get("start") or 1))
                # ★ 用户要求：跳过（不可发布 / 已发过）之后要**回主页点下一个作品**，
                #   一直往下找，直到**真正发够 count 个**为止。
                #   所以这里不是固定区间，而是从 _st 开始一直往上扫。
                _scan_max = _st + 40          # 最多往下扫 40 个，防止无限
                # ★★ 预检（2026-10-28）：不要等生成完才发现发不出去
                _pre_ok = True
                try:
                    from core import doubaoquota as _dq0
                    _dacc = (g.get("doubao_account_id") or "").strip()
                    if _dacc:
                        _qi = _dq0.info(_dacc)
                        if _qi.get("full"):
                            job.log("⛔ 这个豆包号今天的生成次数已经用完了（%d/%d）"
                                    " —— 跳过这一组"
                                    % (_qi["count"], _qi["limit"]))
                            _pre_ok = False
                except Exception:
                    pass
                try:
                    _pacc = (g.get("publish_account_id") or "").strip()
                    if _pre_ok and _pacc:
                        _pa = store.get_account(_pacc) or {}
                        _stt = str(_pa.get("status") or "")
                        if _stt in ("need_login", "expired", "login_expired"):
                            job.log("⛔ 发布号「%s」还没登录（%s）—— 跳过这一组，"
                                    "先去「账号」里扫码登录"
                                    % (_pa.get("display_name") or _pacc, _stt))
                            _pre_ok = False
                except Exception:
                    pass
                if not _pre_ok:
                    job.log("   这一组不跑（不消耗豆包次数）")
                    try:
                        job.set(status="success", progress=100,
                                message="预检没过，这一组跳过")
                    except Exception:
                        pass
                    continue

                job.log("从第 %d 个作品开始，要发 %d 个"
                        "（跳过不可发布/已发过的，继续往下找）"
                        % (_st, g["count"]))
                n = _st
                _fail_streak = 0
                _img_streak = 0
                _login_fail = 0
                _stop_group = False        # 连续图文/打不开到阈值就停这一组
                # 连续已仿过作品计数（用户要求：连续 5 个就结束这一组）
                _skip_streak = 0
                _openfail_streak = 0
                while done < g["count"] and n <= _scan_max:
                    if job.cancel.is_set():
                        raise Stopped()
                    job.set(progress=25 + int(65 * (n - _st)
                                                / max(1, g["count"])))
                    job.log("")
                    job.log("--- 第 %d 个作品（本组第 %d/%d 个）---"
                            % (n, n - _st + 1, g["count"]))
                    # ★ 用户要求：仿品一个作品发布完之后，把抖音窗口关掉（省显存），
                    #   下一个作品再重新打开。所以每次进来先确认窗口还在。
                    try:
                        if not getattr(acc, "_dummy", None):
                            pass
                    except Exception:
                        pass
                    try:
                        ctx, page = await self.browsers.open_context(acc["id"])
                        client = DouyinWebClient(page, ctx, job.log,
                                                 account_id=acc["id"])
                        # ★ 重开窗口时页面是 about:blank，这时候判断登录态一定是
                        #   "未登录" -> LoginExpired -> 一直往下扫 40 个作品全失败
                        #   （用户看到「本组第 39/2 个」就是这么来的）。
                        #   所以**先导航到目标主页**，有真实页面再判登录。
                        _land = home or getattr(config, "DOUYIN_WEB_HOME",
                                                "https://www.douyin.com/")
                        try:
                            await page.goto(_land,
                                            wait_until="domcontentloaded",
                                            timeout=60_000)
                            await asyncio.sleep(4.0)
                        except Exception as _ge:
                            job.log("  ⚠ 导航有点慢（继续）：%s" % str(_ge)[:60])
                        # 别先去自己主页（goto_self=False）
                        await client.ensure_login(cancel=job.cancel,
                                                  interactive=False,
                                                  goto_self=False)
                        client._attach_product_capture()
                        if home:
                            job.log("  重新打开抖音窗口，回目标主页…")
                            await page.goto(home, wait_until="domcontentloaded",
                                            timeout=60_000)
                            await asyncio.sleep(6.0)
                        # ★ 重开的窗口也不要弹出来
                        try:
                            from core import winwin as _w

                            _h = _w.hwnd_of(str(store.profile_path(acc["id"])))
                            if _h:
                                await asyncio.to_thread(_w.sink, _h)
                        except Exception:
                            pass
                    except Exception as exc:
                        _msg = str(exc)
                        job.log("  ⚠ 打开抖音窗口失败：%s" % _msg[:80])
                        # ★ 「这个抖音号还没登录」这种是**环境坏了**，
                        #   继续往下一个作品扫也是白扫（用户看到扫到 39/2、40/2）。
                        #   直接停这一组，让人去登录。
                        if "不再打开新的浏览器窗口" in _msg or "已停止" in _msg:
                            job.log("  已停止（不会再打开新窗口）—— 这一组结束")
                            _stop_group = True
                            break
                        if "还没登录" in _msg or "LoginExpired" in _msg:
                            # ★ 用户反馈：3 组并行时总有一组仿完 1 个就停，
                            #   账号其实是好的 —— 是**并发抢资源时页面没渲染完**，
                            #   _is_logged_in 读到未登录就判死了。
                            #   现在：多等一会儿再复核，连续 2 个作品都判失败才真的停。
                            job.log("  ⚠ 这次判定未登录，先不急着停 —— 复核一次…")
                            _relogin_ok = False
                            for _rt in range(1, 6):
                                if job.cancel.is_set():
                                    raise Stopped()
                                await asyncio.sleep(4.0 + _rt * 2)
                                try:
                                    await self.browsers.close_context(acc["id"])
                                except Exception:
                                    pass
                                try:
                                    ctx, page = await self.browsers.open_context(
                                        acc["id"])
                                    client = DouyinWebClient(
                                        page, ctx, job.log, account_id=acc["id"])
                                    if home:
                                        await page.goto(
                                            home, wait_until="domcontentloaded",
                                            timeout=60_000)
                                        await asyncio.sleep(6.0)
                                    await client.ensure_login(
                                        cancel=job.cancel, interactive=False)
                                    client._attach_product_capture()
                                    _relogin_ok = True
                                    job.log("  ✅ 复核第 %d 次：登录其实是好的，"
                                            "继续" % _rt)
                                    break
                                except Exception as _re:
                                    job.log("     复核第 %d 次仍失败：%s"
                                            % (_rt, str(_re)[:60]))
                            if _relogin_ok:
                                n += 1
                                continue
                            _login_fail += 1
                            job.log("  ❌ 连续 %d 次判定未登录 —— 这一组停下"
                                    % _login_fail)
                            job.log("     到「设置 → 账号」里给这个抖音号重新扫码登录")
                            break
                        _fail_streak += 1
                        if _fail_streak >= 3:
                            job.log("  ❌ 连续 %d 个作品都打不开 —— 这一组停下"
                                    % _fail_streak)
                            break
                        n += 1
                        continue

                    try:
                        url = await client.open_work(n, cancel=job.cancel)
                    except Exception as exc:
                        _m = str(exc)
                        if "closed" in _m.lower() or "Target page" in _m:
                            job.log("  ❌ 抖音窗口已经不在了（%s）" % _m[:60])
                            job.log("     重新打开抖音号窗口再继续…")
                            try:
                                ctx, page = await self.browsers.open_context(acc["id"])
                                client = DouyinWebClient(
                                    page, ctx, job.log, account_id=acc["id"])
                                await client.ensure_login(cancel=job.cancel,
                                                          interactive=False)
                                if home:
                                    await page.goto(home,
                                                    wait_until="domcontentloaded",
                                                    timeout=60_000)
                                    await asyncio.sleep(5.0)
                                client._attach_product_capture()
                                url = await client.open_work(n, cancel=job.cancel)
                            except Exception as exc2:
                                job.log("  ❌ 重开窗口也失败：%s" % str(exc2)[:80])
                                job.log("     这一组先停下")
                                break
                        else:
                            job.log("  打开作品出错：%s" % _m[:80])
                            url = ""
                    if not url:
                        _openfail_streak += 1
                        job.log("  第 %d 个作品没打开，跳过（连续第 %d 个）"
                                % (n, _openfail_streak))
                        if _openfail_streak >= 5:
                            job.log("  ⛔ 连续 5 个作品都打不开 —— 停止这一组")
                            job.log("     一般是：主页结构变了 / 页面没加载出来 / 账号状态异常")
                            _stop_group = True
                            break
                        try:
                            if home:
                                await page.goto(home,
                                                wait_until="domcontentloaded",
                                                timeout=40_000)
                                await asyncio.sleep(2.0)
                        except Exception:
                            pass
                        n += 1
                        continue
                    job.log("  作品地址：%s" % url[:120])

                    # ★ 用户要求：目标是图文作品（没有视频）就停这一组。
                    #   连续 3 个都是图文 -> 说明这个号基本没视频，继续扫没意义。
                    try:
                        _is_img = await client.is_image_work()
                    except Exception:
                        _is_img = False
                    if _is_img:
                        _img_streak += 1
                        job.log("  ⚠ 这个作品是**图片**（没有视频），跳过")
                        if _img_streak >= 3:
                            job.log("  ❌ 连续 %d 个作品都是图片 —— 这个号没有"
                                    "可用的视频作品，这一组停下" % _img_streak)
                            _stop_group = True
                            break
                        n += 1
                        continue
                    else:
                        _img_streak = 0
                    # ★ 新需求1：勾了「截取作品文案」就把这条作品的文案（去掉 #标签）
                    #   存进作品简介素材库 data/仿品文案.txt，下次随机抽取就能用到。
                    if g.get("save_caption"):
                        try:
                            _cap = (await client.read_work_caption() or "").strip()
                            if _cap and len(_cap) >= 6:
                                _f = config.DATA_DIR / "仿品文案.txt"
                                _old = ""
                                try:
                                    if _f.is_file():
                                        _old = _f.read_text(encoding="utf-8",
                                                            errors="replace")
                                except Exception:
                                    _old = ""
                                if _cap not in _old:
                                    with open(_f, "a", encoding="utf-8") as _fh:
                                        if _old and not _old.endswith("\n"):
                                            _fh.write("\n")
                                        _fh.write(_cap + "\n")
                                    job.log("  ✅ 已把作品文案存进素材库：%s"
                                            % _cap[:50])
                                else:
                                    job.log("  这段文案素材库里已经有了，跳过")
                            else:
                                job.log("  ⚠ 没读到作品文案（可能页面结构不同），跳过")
                        except Exception as _ce:
                            job.log("  ⚠ 截取文案失败（不影响发布）：%s"
                                    % str(_ce)[:70])


                    # 等一会儿让详情接口回来（商品信息就在里面）
                    await asyncio.sleep(3.0)

                    # ---- ④ 解析购物车商品 ----
                    # ★ 用户反馈：作品明明挂了商品却"没解析到"。
                    #   详情接口有时晚回来（尤其刚打开页面），所以重试 3 次、
                    #   每次多等 3 秒，并把诊断信息写进日志。
                    got = {}
                    for _rt in range(1, 4):
                        got = await client._extract_cart_product(
                            cancel=job.cancel) or {}
                        if got.get("product_id"):
                            if _rt > 1:
                                job.log("  ✅ 第 %d 次解析到商品了" % _rt)
                            break
                        try:
                            _n_pl = len(getattr(client, "_prod_payloads", []) or [])
                        except Exception:
                            _n_pl = -1
                        job.log("  第 %d 次没解析到商品（已抓到 %s 条接口数据），"
                                "再等 3 秒重试…" % (_rt, _n_pl))
                        await asyncio.sleep(3.0)
                    pid = got.get("product_id") or ""
                    plink = got.get("link") or ""
                    if not pid:
                        job.log("  ⚠ 没解析到购物车商品（这个作品可能没挂商品）")
                        job.log("    诊断：抓到 %s 条接口数据，页面标题=%s"
                                % (len(getattr(client, "_prod_payloads", []) or []),
                                   (client.page.title() if False else "")))
                        job.log("    把这段日志发我，我加新的解析路径")
                        n += 1
                        continue
                    _openfail_streak = 0
                    job.log("  ✅ 商品 ID：%s（来源：%s）"
                            % (pid, got.get("how") or "?"))
                    job.log("  商品链接：%s" % plink[:110])

                    # ★ 全局黑名单：这个商品平台判过「不可推广」-> 所有号都跳过
                    _why = self._fp_is_blocked(pid)
                    if _why:
                        job.log("  🚫 这个商品在「不可发布名单」里（%s），跳过" % _why)
                        job.log("     回主页点下一个作品…")
                        try:
                            if home:
                                await page.goto(home,
                                                wait_until="domcontentloaded",
                                                timeout=45_000)
                                await asyncio.sleep(2.5)
                        except Exception:
                            pass
                        n += 1
                        continue

                    # ★ 这个发布号已经发过这个商品 -> 跳过，找下一个作品
                    #   （用户要求：从下一个没发过的作品开始算第一个）
                    if self._fp_is_done(g["publish_account_id"], pid):
                        # ★ 用户要求：连续 5 个作品都"已经仿过"就结束这一组
                        _skip_streak += 1
                        _rec = self._fp_done_when(g["publish_account_id"], pid)
                        job.log("  ⏭ 这个发布号已经发过这个商品了，跳过这个作品"
                                "（连续第 %d 个）" % _skip_streak)
                        if _skip_streak >= 5:
                            job.log("  ✅ 连续 5 个作品都仿过了 —— 这一组到此结束")
                            break
                        if _rec:
                            job.log("     记录时间：%s（如果是以前跑的，属正常跳过）"
                                    % _rec)
                        job.log("     回主页点下一个作品…")
                        # ★ 跳过也要回主页，否则下一个 open_work 找不到格子
                        try:
                            if home:
                                await page.goto(home,
                                                wait_until="domcontentloaded",
                                                timeout=45_000)
                                await asyncio.sleep(2.5)
                        except Exception:
                            pass
                        n += 1
                        continue

                    # ---- ⑤ 抓商品图（仿品的第 2 张图）----
                    # 先直接用 anchor_info 里给的商品图 URL（最快最准，不用开商品页）
                    img_path = ""
                    _img_url = (got.get("image") or "").strip()
                    if _img_url:
                        try:
                            job.log("  商品图 URL（来自视频详情）：%s" % _img_url[:100])
                            blob = await client._fetch_bytes(_img_url)
                            if blob and len(blob) > 500:
                                import time as _t
                                # ★ 按真实格式存（抖音给的是 WebP，存成 .jpg
                                #   有些地方会当成坏图）
                                _ext = ".jpg"
                                if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
                                    _ext = ".webp"
                                elif blob[:8] == b"\x89PNG\r\n\x1a\n":
                                    _ext = ".png"
                                elif blob[:2] == b"\xff\xd8":
                                    _ext = ".jpg"
                                dst = config.UPLOAD_DIR / ("fangpin_%s_%d%s"
                                    % (job.id[-4:], int(_t.time()), _ext))
                                dst.parent.mkdir(parents=True, exist_ok=True)
                                dst.write_bytes(blob)
                                img_path = str(dst)
                                job.log("  商品图已保存：%s（%.0f KB）"
                                        % (dst.name, len(blob) / 1024.0))
                        except Exception as exc:
                            job.log("  直接下商品图失败：%s" % str(exc)[:60])
                    if not img_path:
                        try:
                            img_path = await client._fetch_product_image(
                                plink, cancel=job.cancel)
                        except DouyinWebCancelled:
                            raise
                        except Exception as exc:
                            job.log("  打开商品页抓图失败：%s" % str(exc)[:70])
                    if not img_path:
                        # ★ 不再直接跳过 —— 用户反馈"明明抓到链接了却什么都没做"。
                        #   交给 _pipeline_core 自己兜底：
                        #     · 先按链接查选品库
                        #     · 再退回用百应账号截图
                        #   真不行它自己会报错，这里至少把流程走完。
                        job.log("  ⚠ 没抓到商品图，交给后面的流程自己兜底"
                                "（会再试选品库 / 百应截图）")

                    # ---- ⑥ 作品简介（勾了才抽）----
                    cap = ""
                    if g.get("use_desc"):
                        cap = self._fangpin_caption()
                        if cap:
                            job.log("  作品简介（随机抽取）：%s" % cap[:60])
                        else:
                            job.log("  ⚠ 文案库是空的（data/仿品文案.txt），这次只发标签")

                    # ---- ⑦ 走一键发布的完整流程 ----
                    sub = {
                        "url": plink,
                        "product_image": img_path,
                        "face_image": g.get("face_image") or "",
                        "bg_image": g.get("bg_image") or "",
                        "prompt": g.get("prompt") or "",
                        "tags": g.get("tags") or [],
                        "caption": cap,
                        "publish_account_ids": [g["publish_account_id"]],
                        "publish_account_id": g["publish_account_id"],
                        "buyin_account_id": g["buyin_account_id"],
                        "doubao_account_id": g["doubao_account_id"],
                        "cart": bool(g.get("cart")),
                        # 传进去，_pipeline_core 好把这个窗口也关掉
                        "douyin_web_account_id": g["douyin_account_id"],
                        # FFmpeg 优化用的音频链接。
                        # ★ 用户要求：**没填就用原作品视频的声音** ——
                        #   仿品本来就要打开这个作品，地址已经在手上了，
                        #   直接拿它当音频源（yt-dlp 能从作品页里抽出音频）。
                        "opt_link": ((g.get("opt_link") or "").strip()
                                     or (url or "").strip()),
                        # 标记一下：这个链接是"原视频"来的（日志好区分）
                        "opt_from_source": not bool(
                            (g.get("opt_link") or "").strip()),
                        "opt_target_seconds": float(g.get("opt_target_seconds") or 0),
                        "video_seconds": float(g.get("video_seconds") or 0),
                        "declare_ai": (g.get("declare_ai") is not False),
                        # ★ 人工审核：做完先存审核台
                        "review_mode": bool(req.get("review_mode")),
                        # ★ 新需求2：这条作品的发布间隔（小时），0=立即发布
                        "schedule_hours": float(g.get("schedule_hours") or 0),
                        "douyin_web_account_id": (g.get("douyin_web_account_id") or "").strip(),
                        # ★ 商品短标题（以前这里漏了 —— 所以仿品永远用 AI 生成的）
                        "cart_short_title": (g.get("cart_short_title") or "").strip()[:10],
                        # ★ 需求4：这一组要不要做自主声明
                        "declare_ai": (g.get("declare_ai") is not False),
                        "douyin_web_account_id": (g.get("douyin_web_account_id") or "").strip(),
                    }
                    _pub_ok = False
                    # ★ 用户要求（2026-10-28）：用豆包之前必须把这一组的抖音窗口关掉
                    #   （以前是"还有人引用就不关"，结果窗口一直挂着占内存）
                    try:
                        await self.browsers.close_context(acc["id"], force=True)
                        job.log("  已关掉抖音窗口（接下来用豆包，省内存）")
                        page = None
                    except Exception as _ce:
                        job.log("  （关抖音窗口失败：%s）" % str(_ce)[:60])
                    try:
                        _st0 = str(getattr(job, "status", "") or "")
                        await self._pipeline_core(job, sub)
                        # ★ _pipeline_core 内部会吞异常并自己 set(status=...)
                        #   → 不能只看"没抛异常"，要看它最后把状态设成了什么
                        _st1 = str(getattr(job, "status", "") or "")
                        _pub_ok = (_st1 == "success")
                        if not _pub_ok:
                            job.log("  ⚠ 这一条没发布成功（状态：%s）—— 不计入成功数"
                                    % (_st1 or _st0 or "unknown"))
                            job.set(status=_st0 or "running")
                    except SkipWork as skip:
                        # FFmpeg 优化失败 -> 整条作品跳过（用户选的是 a）
                        job.log("  ⏭ 这个作品跳过：%s" % str(skip)[:100])
                        job.log("     继续找下一个作品…")
                        n += 1
                        continue
                    except DoubaoQuotaExceeded as qe:
                        job.log("⛔ 豆包额度用尽（%s）—— 这一组停下"
                                % str(qe)[:60])
                        break
                    except CartLimitExceeded as cle:
                        job.log("⛔ 购物车数量已达上限（%s）—— 这一组停下"
                                % str(cle)[:70])
                        job.log("   已给该发布号打上「购物车上限」标识")
                        break
                    except CartRejected as rej:
                        # ★ 平台拒绝这条商品链接 -> 不发布，记全局黑名单，下一个作品
                        job.log("  ❌ 平台拒绝了这条商品链接：%s" % str(rej)[:90])
                        job.log("     已记入「不可发布名单」（所有发布号都会跳过它）")
                        job.log("     跳过这个作品，去下一个…")
                        self._fp_mark_blocked(pid, str(rej),
                                             got.get("title") or "",
                                             img_path)
                        n += 1
                        continue
                    except Stopped:
                        raise
                    except Exception as exc:
                        job.log("  ⚠ 第 %d 个作品失败（继续下一个）：%s"
                                % (n, str(exc)[:90]))
                    # ★ 发布成功 -> 计数 + 记一条「这个号发过这个商品」
                    #   （这几行之前被错误地塞进了 except CartRejected 里，成了死代码，
                    #     所以日志一直写「成功仿了 0 个作品」）
                    if _pub_ok:
                        done += 1
                        _fail_streak = 0
                        _skip_streak = 0
                        self._fp_mark_done(g["publish_account_id"], pid)
                        job.log("  ✅ 第 %d 个作品完成（已记录：这个号发过商品 %s）"
                                % (n, pid))
                        # ★★ 需求2：勾了「千川全域投放」就发一个作品跑一次
                        #   （用户确认：每组各自选号；失败不影响已发布的作品）
                        if g.get("qianchuan_enabled"):
                            _qc_stop = await self._run_qianchuan_for_group(job, g)
                            if _qc_stop:
                                job.log("⛔ 千川那边要停这一组了")
                                break
                    # 发布完回到主页，方便打开下一个作品
                    try:
                        if home and page is not None:
                            await page.goto(home, wait_until="domcontentloaded",
                                            timeout=45_000)
                            await asyncio.sleep(3.0)
                    except Exception:
                        pass
                    # ★ 这一个作品彻底结束了（发布完/跳过），把抖音窗口关掉，
                    #   下一个作品再开 —— 同屏最多只有 1 个窗口，省显存。
                    try:
                        await self.browsers.close_context(acc["id"], force=True)
                        job.log("  已关掉抖音窗口（下一个作品再开）")
                    except Exception:
                        pass

                    # ★★ 需求1（用户确认）：**组内间隔**
                    #   第 1 个作品发布成功后，等 N 小时再仿第 2 个。
                    #   · 等待期间把窗口全关掉（用户选 a：省内存），到点再重开
                    #   · 等待期间点「停止」能立刻中断
                    if _pub_ok and done < g["count"]:
                        try:
                            _gap_h = float(g.get("schedule_hours") or 0)
                        except Exception:
                            _gap_h = 0.0
                        if _gap_h > 0:
                            _gap_h = max(1.0, _gap_h)   # 用户确认：最小 1 小时
                            _secs = _gap_h * 3600.0
                            import time as _t
                            _end = _t.time() + _secs
                            job.log("⏳ 组内间隔：第 %d 个已发布，等 %g 小时后"
                                    "再仿下一个（预计 %s）"
                                    % (done, _gap_h,
                                       _t.strftime("%m-%d %H:%M",
                                                   _t.localtime(_end))))
                            # 等待期间把其它窗口也关掉（省内存，用户选 a）
                            # ★ 只关自己的窗口（别的分组可能正在用豆包）
                            await self._close_windows_except(
                                owned=[acc.get("id") if isinstance(acc, dict) else str(acc or "")],
                                log=job.log)                        
                            while True:
                                if job.cancel.is_set():
                                    raise Stopped()
                                _left = _end - _t.time()
                                if _left <= 0:
                                    break
                                # 每 5 秒醒一次，保证「停止」能马上生效
                                await asyncio.sleep(min(5.0, _left))
                            job.log("⏳ 等待结束，开始仿下一个作品")
                    n += 1        # ★ 下一个作品

                job.log("")
                job.log("这一组完成：成功仿了 %d 个作品" % done)

                try:
                    await self.browsers.close_context(acc["id"], force=True)
                except Exception:
                    pass

            job.set(status="success", progress=100,
                    message="仿品第 3 步完成（取得作品地址，生成与发布待下一步）")
        except Stopped:
            job.set(status="stopped", message="已停止")
        except DouyinWebCancelled:
            job.set(status="stopped",
                    message="滑块验证没在 60 秒内完成，这个窗口的任务已停掉")
            job.log("❌ 滑块 60 秒没滑，任务停止")
        except Exception as exc:
            job.set(status="failed", message=str(exc)[:180])
            job.log("仿品失败：%s" % exc)



    # ======================================================================
    # 选品车（2026-10-28 新功能）
    # ======================================================================
    def start_pickcart_scrape(self, req: Dict[str, Any],
                              source: str = "manual") -> Dict[str, Any]:
        """用「大百应号」去选品车抓 N 个商品（图 + 链接）。"""
        acc = (req.get("buyin_account_id") or "").strip()
        try:
            limit = int(req.get("limit") or 10)
        except Exception:
            limit = 10
        limit = max(1, min(60, limit))
        if not acc:
            raise ValueError("请先选「大百应号」")
        job = self._new_job(kind="pickcart", nickname="选品车抓取")
        job.account_id = acc
        job.source = source
        job.set(status="pending", progress=0, message="等待开始")
        job.log("选品车抓取：共 %d 个商品（用大百应号）" % limit)
        try:
            job.rerun_payload = {"type": "cart",
                                 "req": dict(req or {})}
        except Exception:
            pass
        self.runner.submit_task(self._run_pickcart_scrape(job, acc, limit), job.id)
        return job.to_dict()

    async def _run_pickcart_scrape(self, job: Job, acc: str, limit: int) -> None:
        from core import buyin_cart, pickcart
        from core.buyin import BuyinCancelled, BuyinClient

        async with self._browser_slot(job):
            job.set(status="running", progress=3)
            ctx = None
            try:
                _a = store.get_account(acc) or {}
                if str(_a.get("status") or "") in ("need_login", "expired", "login_expired"):
                    raise ValueError("这个大百应号还没登录（%s）" % _a.get("status"))
                ctx, page = await self.browsers.open_context(acc)
                client = BuyinClient(page, ctx, job.log, account_id=acc)
                await client.ensure_login(cancel=job.cancel, timeout=120)
                job.set(progress=10)
                res = await buyin_cart.scrape(
                    client, limit, job.log, cancel=job.cancel,
                    set_title="选品车 %s" % time.strftime("%m-%d %H:%M"))
                items = (res or {}).get("items") or []
                _no_link = [x for x in items if not (x.get("url") or "").strip()]
                if _no_link:
                    job.log("⚠ 有 %d 个商品没拿到链接（选品车页面拿不到可靠商品 ID），"
                            "这些先不能用于发布" % len(_no_link))
                if not items:
                    raise ValueError("一个商品都没抓到（看上面日志）")
                st = pickcart.add_set(res.get("title") or "选品车", items,
                                      account=acc)
                job.result = {"set_id": st.get("id"), "count": len(items),
                              "items": items}
                job.log("✅ 选品车抓好了：%d 个商品，批次 %s"
                        % (len(items), st.get("id")))
                job.set(status="success", progress=100,
                        message="选品车抓取完成：%d 个商品" % len(items))
            except (BuyinCancelled, Stopped):
                job.set(status="stopped", message="已停止")
            except Exception as exc:
                job.set(status="failed", message=str(exc)[:180])
                job.log("选品车抓取失败：%s" % str(exc)[:160])
            finally:
                job.finished_at = time.time()
                try:
                    if acc:
                        await self.browsers.close_context(acc, force=True)
                except Exception:
                    pass

    def _next_audio_idx(self, target: str) -> int:
        """
        取「这条该用目标号第几个作品」的序号（从 0 开始）。

        ★ 2026-11-01：之前把序号写在 json 文件里，某些情况下没写进去
          → 每条都拿 0 → 每条都用第 1 个作品的音频。
          现在以**进程内存**为准（一定递增），同时尽量写回文件供下次任务接着用。
        """
        t = str(target or "").strip()
        if not t:
            return 0
        try:
            if not getattr(self, "_audio_seq", None):
                self._audio_seq = {}
            i = int(self._audio_seq.get(t, 0))
        except Exception:
            i = 0
        try:
            self._audio_seq[t] = i + 1
        except Exception:
            pass
        try:
            from core import targets as _tg
            _tg.save_seq(t, i + 1)
        except Exception:
            pass
        return i

    def _pickcart_split(self, pool, groups):
        """
        把商品分给各分组。

        ★ 2026-11-01 用户反馈：2 组各要 2 个、但这一批只有 2 个商品时，
          以前"第一组把商品全拿走了，第二组一个都没有" → 看起来像"只识别了 1 组"。
          现在改成**轮流分**（第1组1个 → 第2组1个 → 第1组1个 …），
          商品不够时每组都能分到，日志里会说清楚谁少拿了。
        返回 (plans, short)
          plans = [(组号, 组配置, [商品…]), …]
          short = 因为商品不够而少拿的分组数
        """
        try:
            caps = []
            for g in groups:
                try:
                    caps.append(max(1, int(g.get("count") or 1)))
                except Exception:
                    caps.append(1)
            got = [[] for _ in groups]
            idx = 0
            # 一轮一轮地发，每轮每个组各拿 1 个，直到都拿满或商品用完
            while idx < len(pool):
                progressed = False
                for gi, g in enumerate(groups):
                    if len(got[gi]) >= caps[gi]:
                        continue
                    if idx >= len(pool):
                        break
                    got[gi].append(pool[idx])
                    idx += 1
                    progressed = True
                if not progressed:
                    break
            plans = []
            short = 0
            for gi, g in enumerate(groups, 1):
                mine = got[gi - 1]
                if not mine:
                    if caps[gi - 1] > 0:
                        short += 1
                    continue
                if len(mine) < caps[gi - 1]:
                    short += 1
                plans.append((gi, g, mine))
            return plans, short
        except Exception:
            return [], 0

    def start_pickcart_run(self, req: Dict[str, Any],
                           source: str = "manual") -> Dict[str, Any]:
        """
        选品车发布：各分组按「排程」发这批商品。

        req = {
          buyin_account_id, set_id,
          groups: [{doubao, publish, count, prompt, tags, cart_auto,
                    face_image, bg_image, declare_ai,
                    schedule_on, start_hour, per_hour, end_hour}],
          start_from_index: 0
        }
        """
        groups = req.get("groups") or []
        if not isinstance(groups, list) or not groups:
            raise ValueError("至少要有一组")
        set_id = (req.get("set_id") or "").strip()
        if not set_id:
            raise ValueError("请先选一批选品车商品")
        # ★ 2026-10-29 用户要求：**每组各起一个任务**，这样多个分组会
        #   像仿品那样并行开各自的浏览器窗口，而不是一个任务串行跑完所有组。
        # ★ 2026-11-01 用户要求：可勾「串行方式一 / 方式二」，默认都不勾（并行多窗口）
        try:
            _serial = int(req.get("serial_mode") or 0)
        except Exception:
            _serial = 0
        if _serial == 1:
            # 方式一：一个分组全部发完 → 再下一个分组（全程只开一个窗口）
            job = self._new_job(kind="pickcart", nickname="选品车 · 串行（按分组）")
            job.source = source
            job.set(status="pending", progress=0, message="等待开始")
            job.log("选品车串行 · 方式一：一个分组发完再下一个（单窗口）")
            sub_req = dict(req)
            sub_req["groups"] = list(groups)
            sub_req["group_no"] = 1
            sub_req["group_total"] = len(groups)
            self.runner.submit_task(self._run_pickcart_run(job, sub_req), job.id)
            return {"ok": True, "jobs": [job.to_dict()], "job": job.to_dict(),
                    "message": "选品车已开始：串行（按分组，单窗口）"}

        if _serial == 2:
            # 方式二：各组第 1 个依次发完 → 各组第 2 个 …（单窗口）
            job = self._new_job(kind="pickcart", nickname="选品车 · 串行（作品轮转）")
            job.source = source
            job.set(status="pending", progress=0, message="等待开始")
            job.log("选品车串行 · 方式二：各组作品轮转发（单窗口）")
            self.runner.submit_task(self._run_pickcart_rounds(job, dict(req)), job.id)
            return {"ok": True, "jobs": [job.to_dict()], "job": job.to_dict(),
                    "message": "选品车已开始：串行（作品轮转，单窗口）"}

        jobs_out = []
        for gi, g in enumerate(groups, 1):
            sub_req = dict(req)
            sub_req["groups"] = [g]
            sub_req["group_no"] = gi
            sub_req["group_total"] = len(groups)
            job = self._new_job(kind="pickcart",
                                nickname="选品车 · 第 %d 组" % gi)
            job.source = source
            job.set(status="pending", progress=0, message="等待开始")
            job.log("选品车发布：第 %d/%d 组" % (gi, len(groups)))
            self.runner.submit_task(self._run_pickcart_run(job, sub_req), job.id)
            jobs_out.append(job.to_dict())
        return {"ok": True, "jobs": jobs_out,
                "job": jobs_out[0] if jobs_out else None,
                "message": "选品车已开始：%d 组并行运行" % len(jobs_out)}

    async def _run_pickcart_run(self, job: Job, req: Dict[str, Any]) -> None:
        from core import doubaoquota, pickcart

        def _s(v) -> str:
            """任何东西都转成安全字符串（dict/None/list 都不会炸 .strip()）"""
            if isinstance(v, str):
                return v.strip()
            if v is None:
                return ""
            if isinstance(v, dict):
                for k in ("url", "link", "value", "id", "name"):
                    if isinstance(v.get(k), str) and v.get(k).strip():
                        return v[k].strip()
                return ""
            return str(v).strip()

        groups = req.get("groups") or []
        set_id = _s(req.get("set_id"))
        st = pickcart.get(set_id) or {}
        pool = list(st.get("items") or [])
        # ★ 串行方式二：由上层指定"这一轮就发这一个商品"
        _ovr = req.get("_pool_override")
        if isinstance(_ovr, list) and _ovr:
            pool = list(_ovr)
        if not pool:
            job.set(status="failed", message="这批选品车没有商品")
            job.log("❌ 这批选品车没有商品，先在「选品车」里抓一次")
            return

        # 按组分配商品（★ 轮流分：商品不够时每组都能拿到一点）
        plans, _short = self._pickcart_split(pool, groups)
        if _short:
            job.log("⚠ 商品不够分：有 %d 个分组没拿满（建议减少「数量」或再抓一批）"
                    % _short)
        if not plans:
            job.set(status="failed", message="没有可分给分组的商品")
            return
        if len(plans) < len(groups):
            job.log("⚠ 有 %d 组没分到商品（这批商品不够分，建议减少数量或再抓一批）"
                    % (len(groups) - len(plans)))

        # ★ 目标抖音号：先把作品列表准备好（所有分组共用）
        _target0 = str(req.get("target_douyin") or "").strip()
        if not _target0:
            try:
                for _g0 in (groups or []):
                    _t0 = str((_g0 or {}).get("target_douyin") or "").strip()
                    if _t0:
                        _target0 = _t0
                        break
            except Exception:
                pass
        job.log("人工审核：%s" % ("开（做完先存审核台，不自动发布）"
                                  if req.get("review_mode") else "关（做完直接发布）"))
        if _target0:
            job.log("目标抖音号（全局）：%s —— 会从它的最新作品轮换取音频"
                    % _target0)
        else:
            job.log("没选目标抖音号：音频只用「每组填的抖音音频链接」")
        _dy_for_target = ""
        # ★ 2026-11-05：只有「勾了 FFmpeg 优化 + 真的填了目标号」才去准备作品，
        #   否则绝不打开抖音搜索（用户反馈：没填也会自动去搜一个目标号）
        _need_target = bool(_target0) and any(
            bool((g or {}).get("opt_on")) for g in (groups or []))
        if _target0 and not _need_target:
            job.log("没勾「FFmpeg 优化」，这次不需要目标号作品，跳过准备")
        if _need_target:
            try:
                _dy_for_target = str(
                    (groups[0] or {}).get("douyin_web") or "").strip()
            except Exception:
                _dy_for_target = ""
            if not _dy_for_target:
                try:
                    from core import store as _st2
                    _dys = _st2.list_accounts(role="douyin") or []
                    if _dys:
                        _dy_for_target = _dys[0]["id"]
                except Exception:
                    pass
            await self._ensure_target_works(job, _target0, _dy_for_target)

        _audio_cursor = 0          # 目标号作品的轮换游标
        ok_n = fail_n = skip_n = 0
        async with self._browser_slot(job):
            job.set(status="running", progress=2)
            try:
                for gi, g, mine in plans:
                    if job.cancel.is_set():
                        raise Stopped()
                    job.log("")
                    job.log("======== 第 %d 组：%d 个商品 ========" % (gi, len(mine)))
                    _pub = _s(g.get("publish"))
                    _dbao = _s(g.get("doubao"))
                    _buy = _s(g.get("buyin")) or _s(req.get("buyin_account_id"))
                    # ★ 和仿品一样的小功能（2026-10-29）
                    _opt_on = bool(g.get("opt_on"))
                    _opt_link = _s(g.get("opt_link"))
                    # ★ 独立开关：勾了才裁剪去水印（默认不勾 = 不裁）
                    _wm_crop = bool(g.get("wm_crop"))
                    # ★ 目标抖音号（没填音频链接时，用它的作品做音频）
                    # ★ 2026-11-10：组里没填就用全局/兜底，别让两个 key 互相覆盖成空
                    _target = (_s(g.get("target_douyin"))
                               or _s(req.get("target_douyin"))
                               or _target0)
                    _dy_web = _s(g.get("douyin_web"))
                    try:
                        _vid_sec = float(g.get("video_seconds") or 0)
                    except Exception:
                        _vid_sec = 0.0
                    try:
                        _opt_target = float(g.get("opt_target_seconds") or 0)
                    except Exception:
                        _opt_target = 0.0
                    # ★ 2026-11-17：没勾「指定成品时长」就**不能**把秒数传下去，
                    #   否则引擎会按这个秒数裁片（用户反馈：没勾却指定了时长）
                    _use_dur = (g.get("use_dur") is not False)
                    if not _use_dur:
                        _opt_target = 0.0
                    _short = _s(g.get("cart_short_title"))[:10]
                    # ★ 排程/穿插：组里没有就读页面底部那几个开关
                    _sch = bool(g.get("schedule_on", req.get("schedule_on")))
                    _start_h = int(g.get("start_hour") or req.get("start_hour") or 9)
                    _per = max(1, int(g.get("per_hour") or 1))
                    _end_h = int(g.get("end_hour") or req.get("end_hour") or 18)
                    _alt = bool(g.get("cart_auto", req.get("alt_cart")))
                    for k, it in enumerate(mine):
                        if job.cancel.is_set():
                            raise Stopped()
                        job.set(progress=min(96, 2 + int(94 * (ok_n + fail_n + skip_n)
                                                       / max(1, sum(len(x[2]) for x in plans)))))
                        # ---- 等排程 ----
                        if _sch:
                            if k == 0:
                                job.log("    ⏳ 这一组按排程发：每 %d 小时一条，"
                                        "到 %d:30 没发完就停" % (_per, _end_h))
                            _slot = await self._wait_pickcart_slot(
                                job, _start_h, _per, k, _end_h)
                            if not _slot:
                                job.log("⛔ 到 %d:30 还没发完 —— 第 %d 组到此终止" % (_end_h, gi))
                                break
                        # ★ 目标号音频：**等豆包出片并保存后**再去抖音截
                        #   （用户 2026-10-30 第 3 次强调顺序：先生成/保存，再截音频）
                        _link_eff = _opt_link
                        _audio_eff = ""
                        _audio_idx = -1
                        if _opt_on and not _link_eff and _target0:
                            # ★ 持久序号：保证每条用"下一个作品"的音频
                            # ★ 2026-11-17：用**这一组/这个预设自己的**目标号
                            #   （工作台里每个预设的目标号可以不同）
                            _audio_idx = self._next_audio_idx(_target or _target0)
                            _audio_cursor += 1
                            job.log("    这一条用目标号第 %d 个作品的音频（序号 %d，豆包出片后再去截）"
                                    % (_audio_idx + 1, _audio_idx))

                        # ---- 带车/不带车穿插 ----
                        # 不勾穿插 => 这一组**全部带购物车**（用户 2026-10-29 确认）
                        # ★ 2026-11-17：工作台的预设可以自己决定带不带车
                        if _alt:
                            _cart = (k % 2 == 0)
                        else:
                            _cart = bool(g.get("cart", True))
                        if k == 0:
                            job.log("    %s" % ("勾了穿插：单数带车、双数不带"
                                                if _alt else
                                                "没勾穿插：这一组全部带购物车"))
                        # ★ 标签统一去掉 #（发布时每个都会自动加 #，
                        #   避免出现「只有第一个标签带 #」）
                        _tags = [] if not _cart else [
                            str(x).strip().lstrip("#").strip()
                            for x in (g.get("tags") or []) if str(x).strip()
                        ]
                        job.log("")
                        job.log("--- 第 %d 组 · 第 %d/%d 个：%s"
                                % (gi, k + 1, len(mine), (it.get("title") or "")[:34]))
                        if _opt_on and _opt_link and not _dy_web:
                            job.log("    ⚠ 填了音频链接但没选抖音号 —— 会用发布号去取音频")
                        if _opt_on and not _opt_link:
                            if _target0:
                                job.log("    没填音频链接 → 用目标号「%s」的作品音频"
                                        "（豆包出片后去抖音截）" % _target0)
                            else:
                                job.log("    ⚠ 勾了 FFmpeg 优化，但既没填音频链接、"
                                        "也没选目标抖音号 —— 这条用豆包原声")
                        job.log("    %s%s"
                                % ("带购物车 + 带标签" if _cart
                                   else "不带购物车 + 不带标签",
                                   "（勾了穿插）" if _alt else ""))
                        _pimg = it.get("image") or ""
                        if not _pimg and it.get("image_url"):
                            try:
                                import urllib.request as _u2
                                import config as _cfg2
                                _dst = _cfg2.UPLOAD_DIR / (
                                    "cart_%s.jpg" % str(it.get("product_id") or "x")[-8:])
                                _dst.parent.mkdir(parents=True, exist_ok=True)
                                with _u2.urlopen(str(it["image_url"]), timeout=20) as _r2:
                                    _dst.write_bytes(_r2.read())
                                _pimg = str(_dst)
                                job.log("  商品图已补下载：%s" % _dst.name)
                            except Exception as _ie:
                                job.log("  商品图补下载失败：%s" % str(_ie)[:50])
                        sub = {
                            "url": _s(it.get("url")),
                            # ★ 2026-11-17（工作台）：商品 ID 也带进去，审核台可追溯
                            "product_id": _s(it.get("product_id")),
                            "product_image": _pimg,
                            "face_image": _s(g.get("face_image")),
                            "bg_image": _s(g.get("bg_image")),
                            "prompt": _s(g.get("prompt")),
                            "tags": _tags,
                            "cart": _cart,
                            "publish_account_ids": [_pub],
                            "publish_account_id": _pub,
                            # ★ 2026-11-17（工作台）：预设里的文案库/标签库/预设名
                            #   一路带到审核台，审核台就不用再选一次
                            "caption_lib": _s(g.get("caption_lib")),
                            "tag_lib": _s(g.get("tag_lib")),
                            "_preset_id": _s(g.get("preset_id")),
                            "_preset_name": _s(g.get("preset_name")),
                            # ★ 必须把选品车这组选的豆包号/百应号传进去，
                            #   否则 _pipeline_core 会自己挑一个（用户反馈：用错豆包号）
                            "doubao_account_id": _dbao,
                            "buyin_account_id": _buy,
                            "caption": _s(g.get("brief")),
                            # ★ FFmpeg 优化 / 音频链接 / 秒数 / 成品时长 / 短标题
                            "opt_link": _link_eff if _opt_on else "",
                            "opt_audio": _audio_eff if _opt_on else "",
                            "target_dy_acc": _dy_for_target if _opt_on else "",
                            "target_audio_idx": _audio_idx,
                            # ★ 用哪个抖音号去抖音截音频（不填链接就不需要）
                            # ★ 2026-11-17：没勾 FFmpeg 优化就**不要**把抖音号传下去，
                            #   否则引擎会去截目标号音频、进而触发 FFmpeg 优化
                            "douyin_web_account_id": _dy_web if _opt_on else "",
                            "opt_target_seconds": _opt_target,
                            "video_seconds": _vid_sec,
                            "cart_short_title": _short,
                            # ★ 选品车已经截过图，别再去百应重截
                            "skip_buyin_shot": True,
                            # ★ 2026-11-05：勾了「额外截图」→ 回百应再截 2 张
                            "extra_shots": bool(g.get("extra_shots")),
                            # ★ 2026-11-09：额外截图固定用**选品车页面选的大百应号**
                            "extra_buyin_account_id": _s(req.get("buyin_account_id")),
                            # ★ 2026-11-10：全部商品图 / 口播文案
                            "extra_all_images": bool(g.get("extra_all_images")),
                            "tts_text": _s(g.get("tts_text")),
                            "template_video": _s(g.get("template_video")),
                            "template_hole": _s(g.get("template_hole")),
                            "template_dur_mode": _s(g.get("template_dur_mode")) or "video",
                            # ★ 语音指令统一用设置页里的（分组不再单独配）
                            # ★ 2026-11-17：口播必须**独立于抖音号**判断。
                            #   以前是 `and not _dy_web`，工作台每个任务都会分配抖音号，
                            #   于是口播永远不生效（用户反馈：填了口播却没用）。
                            #   规则：只要没有更优先的音源（FFmpeg 优化下的链接/目标号音频），
                            #   有口播文案就用口播。
                            "tts_use": bool(_s(g.get("tts_text"))) and (
                                (not _opt_on)
                                or (not _opt_link and not _target)),
                            # 调试用：上面算完立刻打一行，便于确认到底有没有口播文案
                            "keep_original_audio": (g.get("keep_prev_audio") is True),
                            # ★ 工作台预设选了文案库 → 简介交给发布时从库里抽，
                            #   不要再用「仿品文案.txt」随机顶一条
                            "use_desc": (not _s(g.get("caption_lib"))),
                            "declare_ai": (g.get("declare_ai") is not False),
                            "schedule_hours": 0.0,
                            "pickcart_skip_capture": True,
                            # ★ 勾了「视频生成」才先点它；不勾就直接上传图片和提示词
                            # ★ 2026-11-10：默认**不点**「视频生成」；
                            #   只有分组里勾了才点（点了会自动把时长调成 5 秒）
                            "video_generate_first": bool(g.get("video_generate_first")),
                            # ★ 裁剪去水印（不勾就不裁）
                            "wm_crop": _wm_crop,
                            # ★ 目标抖音号（取音频用）
                            # ★ 没勾 FFmpeg 优化时不要传：传了引擎就会去截音频、
                            #   触发优化（这正是"没勾优化却出现优化/指定时长"的根因）
                            "target_douyin": _target if _opt_on else "",
                            # ★ 人工审核：做完先存审核台（不打开创作者中心）
                            "review_mode": bool(req.get("review_mode")),
                        }
                        # ★ 发布间隔（分钟）：距上一条发布成功不足 N 分钟就等
                        _gap_min = float(req.get("gap_minutes") or 0)
                        _gap_from = float(req.get("_gap_last_ts") or 0)
                        if _gap_min > 0 and _gap_from > 0:
                            _wait = _gap_min * 60 - (time.time() - _gap_from)
                            if _wait > 0:
                                job.log("  ⏳ 发布间隔：还要等 %.1f 分钟才发下一条"
                                        % (_wait / 60))
                                try:
                                    job.next_at = time.time() + _wait
                                except Exception:
                                    pass
                                await asyncio.sleep(min(_wait, _gap_min * 60))
                                try:
                                    job.next_at = 0
                                except Exception:
                                    pass
                        _st0 = str(getattr(job, "status", "") or "")
                        try:
                            _tt = str(sub.get("tts_text") or "")
                            job.log("  口播文案：%d 字；用口播=%r；分组抖音号=%r"
                                    % (len(_tt), sub.get("tts_use"),
                                       _s(g.get("douyin_web"))))
                            await self._pipeline_core(job, sub)
                            _ok = (str(getattr(job, "status", "") or "") == "success")
                            if _ok:
                                req["_gap_last_ts"] = time.time()
                        except SkipWork as sk:
                            job.log("  ⏭ 跳过：%s" % str(sk)[:80])
                            skip_n += 1
                            continue
                        except DoubaoQuotaExceeded as qe:
                            job.log("⛔ 豆包额度用尽（%s）—— 停止" % str(qe)[:50])
                            fail_n += 1
                            break
                        except Stopped:
                            raise
                        except Exception as exc:
                            job.log("  ❌ 失败：%s" % str(exc)[:100])
                            _ok = False
                        if not _ok:
                            try:
                                job.set(status=_st0 or "running")
                            except Exception:
                                pass
                            fail_n += 1
                            job.log("  ➡ 继续下一个")
                            continue
                        ok_n += 1
                        job.log("  ✅ 已发布（累计成功 %d）" % ok_n)
                job.log("")
                job.log("======== 选品车发布完成 ========")
                job.log("成功 %d ｜ 跳过 %d ｜ 失败 %d" % (ok_n, skip_n, fail_n))
                job.result = {"ok": ok_n, "skip": skip_n, "fail": fail_n}
                job.set(status="success", progress=100,
                        message="选品车发布完成：成功 %d" % ok_n)
            except Stopped:
                job.set(status="stopped", message="已停止")
            except Exception as exc:
                import traceback as _tb
                job.set(status="failed", message=str(exc)[:180])
                job.log("选品车发布失败：%s" % str(exc)[:160])
                for _ln in _tb.format_exc().splitlines()[-6:]:
                    job.log("   " + _ln.strip()[:150])
            finally:
                job.finished_at = time.time()
                try:
                    # ★ 只关本任务窗口（别的分组可能还在跑）
                    await self._close_windows_except(owned=[], log=job.log, note="")
                except Exception:
                    pass

    async def _ensure_target_works(self, job: Job, target: str,
                                   dy_acc: str) -> list:
        """
        确保「目标抖音号」的作品链接已经缓存（从新到旧）。

        用户要求（2026-10-30）：选品车所有分组都从这个号的最新作品开始取音频，
        每条取一首不同的（取完从头循环）。
        """
        from core import targets as _tg

        info = _tg.get_target(target) or {}
        works = info.get("works") or []
        if works and (time.time() - float(info.get("works_at") or 0) < 6 * 3600):
            return works
        if not dy_acc:
            job.log("  ⚠ 没有可用的抖音号去打开目标主页（先添加一个抖音号）")
            return []
        job.log("  正在打开目标抖音号「%s」主页，收集最新作品…" % target)
        ctx = page = None
        try:
            ctx, page = await asyncio.wait_for(
                self.browsers.open_context(dy_acc), timeout=75)
            from core.douyin_web import DouyinWebClient
            cli = DouyinWebClient(page, ctx, job.log, account_id=dy_acc)
            home = await cli._find_user_link(target)
            if not home:
                await cli.search_user(target, cancel=job.cancel)
                home = await cli._find_user_link(target)
            if not home:
                job.log("  ⚠ 没找到目标抖音号主页：%s" % target)
                return []
            await page.goto(home, wait_until="domcontentloaded", timeout=60000)
            await asyncio.sleep(5.0)
            # ★ 顺便把昵称/抖音号/头像补进库里（用户要求：先只录号，进主页再补资料）
            try:
                prof = await cli.capture_profile(download_avatar=True,
                                                 goto_self=False)
                _tg.update_profile(target,
                                   nickname=str(prof.get("nickname") or ""),
                                   douyin_id=str(prof.get("douyin_id") or ""),
                                   home_url=home,
                                   avatar=str(prof.get("avatar") or ""))
                if prof.get("nickname"):
                    job.log("  目标号资料已记录：%s" % prof.get("nickname"))
            except Exception:
                pass
            from core.targetworks import collect_work_links
            works = await collect_work_links(page, limit=30, log=job.log)
            if works:
                _tg.save_works(target, works)
                job.log("  目标号作品已缓存 %d 个（会按顺序轮换取音频）"
                        % len(works))
        except Exception as exc:
            job.log("  ⚠ 收集目标号作品失败：%s" % str(exc)[:90])
        finally:
            try:
                if ctx is not None:
                    await self.browsers.close_context(dy_acc)
            except Exception:
                pass
        return works

    async def _ensure_work_page(self, page, job: "Job", want_url: str) -> bool:
        """
        确认当前页就是**这条作品**（URL 里的视频 id 对得上）。
        对不上就强制再 goto 一次；还是不对就返回 False（让上层换下一条作品）。
        """
        import re as _re2
        try:
            m = _re2.search(r"/video/(\d{8,})", str(want_url or ""))
            if not m:
                return True      # 不是标准作品页，不拦
            wid = m.group(1)
            for _ in range(3):
                try:
                    cur = str(page.url or "")
                except Exception:
                    cur = ""
                if wid in cur:
                    return True
                job.log("  ⚠ 当前页不是这条作品（想要 %s，页面 %s），重新打开…"
                        % (wid, cur[:60]))
                try:
                    await page.goto(want_url, wait_until="domcontentloaded",
                                    timeout=60000)
                except Exception:
                    pass
                await asyncio.sleep(3.0)
            cur = str(page.url or "")
            if wid in cur:
                return True
            job.log("  ❌ 打不开这条作品，换下一条")
            return False
        except Exception:
            return True

    async def _target_audio_for_item(self, job: Job, target: str,
                                     dy_acc: str, idx: int):
        """
        打开目标号主页 → 拿到作品链接 → **直接打开那条作品** → 截它的音频。

        用户反馈（2026-10-30）：点卡片经常点不开。
        所以这里优先走"直接打开作品 URL"（最稳），点卡片只作兜底。
        返回音频路径；拿不到返回 None（上层用豆包原声，不阻断发布）。
        """
        if not target or not dy_acc:
            return None
        # ★ 2026-11-04：页面会被别的任务关掉（Target page/context closed），
        #   先关掉这个抖音窗口重开一次再试；两次都失败就返回 None（跳过这个商品）
        for _attempt in (1, 2):
            try:
                return await self._target_audio_once(job, target, dy_acc, idx)
            except Exception as exc:
                _msg = str(exc)
                _closed = ("Target page, context or browser has been closed" in _msg
                           or "Target closed" in _msg
                           or "has been closed" in _msg)
                if not _closed:
                    raise
                job.log("  ⚠ 抖音页面被关掉了（%s）" % _msg[:50])
                try:
                    await asyncio.wait_for(
                        self.browsers.close_context(dy_acc, force=True), timeout=30)
                    job.log("  已关闭抖音窗口，0.8 秒后重开再试一次…")
                except Exception:
                    pass
                await asyncio.sleep(0.8)
                if _attempt == 2:
                    job.log("  ⏭ 两次都打不开抖音页面，跳过这个商品的音频")
                    return None
        return None

    async def _target_audio_once(self, job: Job, target: str,
                                 dy_acc: str, idx: int):
        ctx = page = None
        try:
            from core import targets as _tg
            from core import videoopt as _vo
            from core.douyin_web import DouyinWebClient
            from core.targetworks import collect_work_links

            info = _tg.get_target(target) or {}
            home = str(info.get("home_url") or "").strip()

            ctx, page = await asyncio.wait_for(
                self.browsers.open_context(dy_acc), timeout=75)
            cli = DouyinWebClient(page, ctx, job.log, account_id=dy_acc)

            if not home:
                job.log("  搜索目标抖音号：%s" % target)
                await cli.search_user(target, cancel=job.cancel)
                home = await cli._find_user_link(target)
            if not home:
                job.log("  ⚠ 没找到目标抖音号主页：%s" % target)
                return None

            job.log("  进入目标号主页，收集作品链接…")
            await page.goto(home, wait_until="domcontentloaded", timeout=60000)
            await asyncio.sleep(4.0)
            try:
                prof = await cli.capture_profile(download_avatar=True,
                                                 goto_self=False)
                _tg.update_profile(target,
                                   nickname=str(prof.get("nickname") or ""),
                                   douyin_id=str(prof.get("douyin_id") or ""),
                                   home_url=home,
                                   avatar=str(prof.get("avatar") or ""))
            except Exception:
                pass

            works = await collect_work_links(page, limit=30, log=job.log)
            if works:
                _tg.save_works(target, works)

            # ① 最稳：直接打开作品页（失败会换下一条作品再试）
            work_url = ""
            _cands = []
            if works:
                for _k in range(min(4, len(works))):
                    _cands.append(works[(idx + _k) % len(works)])
            if _cands:
                w = _cands[0]
                _n_works = len(works)
                job.log("  目标号第 %d/%d 个作品：%s"
                        % (idx % _n_works + 1, _n_works,
                           (w.get("desc") or w.get("url") or "")[:40]))
                work_url = str(w.get("url") or "")
                job.log("  第 %d 条作品：%s" % (idx % len(works) + 1,
                                              (w.get("desc") or work_url)[:50]))
            if work_url:
                try:
                    await page.goto(work_url, wait_until="domcontentloaded",
                                    timeout=60000)
                    await asyncio.sleep(5.0)
                except Exception as exc:
                    job.log("  打开作品页超时（继续试抽音频）：%s" % str(exc)[:60])
            else:
                # ② 兜底：点卡片
                try:
                    work_url = await cli.open_work(index=(idx % 30) + 1,
                                                   cancel=job.cancel)
                except Exception as exc:
                    job.log("  点开作品失败：%s" % str(exc)[:70])
                if not work_url:
                    try:
                        work_url = page.url
                    except Exception:
                        work_url = home
            job.log("  当前作品页：%s" % str(work_url)[:90])

            for _ci, _w2 in enumerate(_cands[:4]):
                try:
                    _want = str(_w2.get("url") or work_url or page.url or "")
                    if not await self._ensure_work_page(page, job, _want):
                        continue
                    if _ci > 0:
                        _u2 = str(_w2.get("url") or "")
                        job.log("  换下一条作品再试：%s"
                                % (_w2.get("desc") or _u2)[:40])
                        await page.goto(_u2, wait_until="domcontentloaded",
                                        timeout=60000)
                        await asyncio.sleep(4.0)
                    aud = await _vo.extract_audio_via_browser(
                        page, ctx, page.url or work_url or home, log=job.log)
                    if aud and Path(aud).is_file():
                        job.log("  ✅ 已截出这条作品的音频：%s"
                                % Path(aud).name)
                        return aud
                except Exception as _ee:
                    job.log("  这条作品取音频失败：%s" % str(_ee)[:70])
            if _cands:
                # 单个作品失败不影响后续：再试当前页
                try:
                    aud = await _vo.extract_audio_via_browser(
                        page, ctx, page.url or work_url or home, log=job.log)
                    if aud and Path(aud).is_file():
                        job.log("  ✅ 已截出这条作品的音频：%s" % Path(aud).name)
                        return aud
                except Exception as _ae:
                    _m = str(_ae)
                    # ★ 页面被关掉 → 抛出去，让外层「关窗口重开再试一次」
                    if ("has been closed" in _m or "Target closed" in _m
                            or "Target page, context or browser" in _m):
                        raise
                    pass

            # ★★ 2026-11-05（用户要求）：作者/作品对不上 → 回首页重新搜索目标号再找作品
            for _rs in range(1, 3):
                try:
                    job.log("  ↻ 页面上的作者/作品对不上，回抖音首页重新搜索目标号「%s」…"
                            % (target or ""))
                    try:
                        await page.goto("https://www.douyin.com/",
                                        wait_until="domcontentloaded", timeout=60_000)
                    except Exception:
                        pass
                    await asyncio.sleep(2.0)
                    _new_home = ""
                    try:
                        await cli.search_user(target, cancel=job.cancel)
                        _new_home = await cli._find_user_link(target)
                    except Exception as _se:
                        job.log("    重新搜索出错：%s" % str(_se)[:60])
                    if not _new_home:
                        job.log("    ⚠ 重新搜索也没找到目标号")
                        break
                    job.log("    重新找到主页：%s" % _new_home[:70])
                    await page.goto(_new_home, wait_until="domcontentloaded",
                                    timeout=60_000)
                    await asyncio.sleep(3.5)
                    _works2 = []
                    try:
                        _works2 = await collect_work_links(page, limit=30, log=job.log)
                    except Exception:
                        _works2 = []
                    if _works2:
                        try:
                            _tg.save_works(target, _works2)
                        except Exception:
                            pass
                        job.log("    重新收集到 %d 个作品，接着试" % len(_works2))
                    if not _works2:
                        job.log("    ⚠ 重新收集作品为空")
                        break
                    _cands2 = []
                    for _k in range(min(4, len(_works2))):
                        _cands2.append(_works2[(idx + _k) % len(_works2)])
                    for _ci2, _w3 in enumerate(_cands2):
                        _u3 = str(_w3.get("url") or "")
                        if not _u3:
                            continue
                        try:
                            if not await self._ensure_work_page(page, job, _u3):
                                continue
                            await page.goto(_u3, wait_until="domcontentloaded",
                                            timeout=60_000)
                            await asyncio.sleep(3.5)
                            _exp2 = ""
                            try:
                                _exp2 = (str(info.get("nickname") or "").strip()
                                         or str(target or "").strip())
                            except Exception:
                                _exp2 = str(target or "").strip()
                            aud = await _vo.extract_audio_via_browser(
                                page, ctx, page.url or _u3, log=job.log,
                                expect_author=_exp2)
                            if aud and Path(aud).is_file():
                                job.log("  ✅ 重搜后截到音频：%s" % Path(aud).name)
                                return aud
                        except Exception as _e3:
                            _m3 = str(_e3)
                            if ("has been closed" in _m3 or "Target closed" in _m3
                                    or "Target page, context or browser" in _m3):
                                raise
                            job.log("    重搜后的作品也不行：%s" % _m3[:60])
                except Exception as _rx:
                    job.log("  重搜流程出错：%s" % str(_rx)[:60])
                    break

            job.log("  ⚠ 没截到音频文件")
            return None
        except Exception as exc:
            job.log("  ⚠ 截目标号音频失败（用原声继续）：%s" % str(exc)[:90])
            return None
        finally:
            try:
                if ctx is not None:
                    await self.browsers.close_context(dy_acc)
            except Exception:
                pass

    async def _run_pickcart_rounds(self, job: Job, req: Dict[str, Any]) -> None:
        """
        串行方式二：以「作品」为单位轮转。

        例：2 组各 2 个 → 第1组第1个 → 第2组第1个 → 第1组第2个 → 第2组第2个
        （全程只开一个窗口）每条之间按「发布间隔」等待。
        """
        from core import pickcart

        def _s(v) -> str:
            if isinstance(v, str):
                return v.strip()
            if v is None:
                return ""
            return str(v).strip()

        try:
            groups = list(req.get("groups") or [])
            set_id = _s(req.get("set_id"))
            st = pickcart.get(set_id) or {}
            pool = list(st.get("items") or [])
            if not pool:
                job.set(status="failed", message="这批选品车没有商品")
                job.log("❌ 这批选品车没有商品，先在「选品车」里抓一次")
                return

            plans, _short2 = self._pickcart_split(pool, groups)
            if _short2:
                job.log("⚠ 商品不够分：有 %d 个分组没拿满" % _short2)
            if not plans:
                job.set(status="failed", message="没有可分给分组的商品")
                return

            queue = []
            _maxn = max(len(x[2]) for x in plans)
            for r in range(_maxn):
                for gi, g, mine in plans:
                    if r < len(mine):
                        queue.append((gi, g, mine[r], r + 1))

            job.log("串行方式二：共 %d 条，按轮转顺序发（%d 组，单窗口）"
                    % (len(queue), len(plans)))
            _gap_ts = 0.0
            for idx, (gi, g, item, k) in enumerate(queue, 1):
                if job.cancel.is_set():
                    raise Stopped()
                if _gap_ts:
                    try:
                        _gm = float(req.get("gap_minutes") or 0)
                    except Exception:
                        _gm = 0
                    if _gm > 0:
                        _w = _gm * 60 - (time.time() - _gap_ts)
                        if _w > 0:
                            job.log("  ⏳ 发布间隔：等 %.1f 分钟" % (_w / 60))
                            try:
                                job.next_at = time.time() + _w
                            except Exception:
                                pass
                            await asyncio.sleep(min(_w, _gm * 60))
                            try:
                                job.next_at = 0
                            except Exception:
                                pass
                job.log("")
                job.log("---- 串行第 %d/%d 条（第 %d 组的第 %d 个）----"
                        % (idx, len(queue), gi, k))
                sub = dict(req)
                sub["groups"] = [dict(g, count=1)]
                sub["_pool_override"] = [item]
                sub["group_no"] = gi
                sub["group_total"] = len(plans)
                try:
                    await self._run_pickcart_run(job, sub)
                except Exception as exc:
                    job.log("  这条失败：%s" % str(exc)[:90])
                _gap_ts = time.time()
            job.log("")
            job.log("======== 选品车串行（方式二）全部完成 ========")
            job.set(status="success", progress=100, message="串行完成")
        except Stopped:
            raise
        except Exception as exc:
            job.set(status="failed", message=str(exc)[:200])
            job.log("❌ 串行发布失败：%s" % str(exc)[:200])

    async def _wait_pickcart_slot(self, job: Job, start_hour: int,
                                  per_hour: int, idx: int,
                                  end_hour: int) -> bool:
        """
        等到"该发第 idx 个"的时间点。

        规则：从 start_hour 点开始，每 per_hour 小时一个坑；
              超过 end_hour:30 还没轮到 → 返回 False（这一组终止）。
        """
        import datetime as _dt

        now = _dt.datetime.now()
        if per_hour <= 0:
            per_hour = 1
        # ★ 2026-10-30 用户要求：勾了排程就**每个分组都排程**，
        #   而且不用死等 9:00 —— 现在（或今天 9:00）起，每 per_hour 小时一条。
        _base = now.replace(hour=start_hour, minute=0, second=0, microsecond=0)
        if _base < now:
            _base = now          # 已经过了今天的开始时间 → 从现在算
        slot = _base + _dt.timedelta(hours=idx * per_hour)
        limit = now.replace(hour=end_hour, minute=30, second=0, microsecond=0)
        if slot > limit:
            job.log("  这个时间点（%s）已经超过 %d:30 了" % (slot.strftime("%H:%M"), end_hour))
            return False
        wait_s = (slot - now).total_seconds()
        if wait_s > 0:
            job.log("⏳ 排程：等到 %s 再发（还有 %.0f 分钟）"
                    % (slot.strftime("%m-%d %H:%M"), wait_s / 60))
            while wait_s > 0:
                if job.cancel.is_set():
                    raise Stopped()
                try:
                    job.next_at = time.time() + float(wait_s)
                except Exception:
                    pass
                await asyncio.sleep(min(10.0, wait_s))
                wait_s = (slot - _dt.datetime.now()).total_seconds()
        return True

    # ======================================================================
    # 工作台（2026-11-17）
    #   · 全局固定预设 + 发布账号引用
    #   · 选品池子（= 选品车批次）+ 两种抓法（自动 / 选品车）
    #   · 一键工作：每个「账号 × 预设」一个任务，豆包号/抖音号随机分配、不够拦下
    # ======================================================================
    @staticmethod
    def _wb_names() -> Dict[str, str]:
        """id -> 昵称（工作台日志/界面用）。"""
        out: Dict[str, str] = {}
        try:
            for a in (store.list_accounts() or []):
                out[str(a.get("id"))] = (a.get("display_name")
                                         or a.get("nickname") or str(a.get("id")))
        except Exception:
            pass
        return out

    @staticmethod
    def _wb_bad_status(a: Dict[str, Any]) -> bool:
        return str((a or {}).get("status") or "") in (
            "need_login", "expired", "login_expired")

    @staticmethod
    def _wb_tts_ready() -> bool:
        """语音合成有没有启用并配好 Key（口播文案要用）。"""
        try:
            st = store.load_settings() or {}
            enabled = bool(st.get("tts_enabled")
                           or getattr(config, "TTS_ENABLED", False))
            if not enabled:
                return False
            provider = str(st.get("tts_provider")
                           or getattr(config, "TTS_PROVIDER", "qwen")).lower()
            if provider == "volc":
                return bool(str(st.get("volc_api_key") or "").strip())
            return bool(str(st.get("tts_api_key") or "").strip())
        except Exception:
            return False

    def _wb_pick_buyin(self, want: str = "") -> str:
        """挑一个可用的百应号（优先设置里指定的）。"""
        try:
            accs = [a for a in (store.list_accounts(role="buyin") or [])
                    if not self._wb_bad_status(a)]
        except Exception:
            accs = []
        want = str(want or "").strip()
        if want and any(str(a.get("id")) == want for a in accs):
            return want
        try:
            from core import workbench as _wb
            got = str((_wb.settings() or {}).get("buyin_account_id") or "")
            if got and any(str(a.get("id")) == got for a in accs):
                return got
        except Exception:
            pass
        return str(accs[0].get("id")) if accs else ""

    # ---------------------------------------------------------------- 采集接口
    def start_workbench_probe(self, req: Dict[str, Any],
                              source: str = "manual") -> Dict[str, Any]:
        """让百应发出一次 material_list 请求，把请求体落盘并生成接口模板。"""
        buyin_id = self._wb_pick_buyin((req or {}).get("buyin_account_id") or "")
        if not buyin_id:
            raise ValueError("没有可用的百应号（先在账号库登录一个百应号）")
        job = self._new_job(kind="wb_probe", nickname="采集百应接口参数")
        job.account_id = buyin_id
        job.source = source
        job.set(status="pending", progress=0, message="等待开始")
        job.log("采集百应接口参数：用百应号 %s 打开选品广场，点一次类目触发列表接口"
                % self._wb_names().get(buyin_id, buyin_id))
        try:
            job.rerun_payload = {"type": "probe",
                                 "req": {"buyin_account_id": buyin_id}}
        except Exception:
            pass
        self.runner.submit_task(self._run_workbench_probe(job, buyin_id), job.id)
        return job.to_dict()

    async def _run_workbench_probe(self, job: Job, buyin_id: str) -> None:
        from core import buyin_search
        from core.buyin import BuyinClient

        async with self._browser_slot(job):
            job.set(status="running", progress=5)
            acc = store.get_account(buyin_id) or {}
            if self._wb_bad_status(acc):
                job.set(status="failed", message="这个百应号还没登录")
                job.log("❌ 百应号「%s」登录态不可用"
                        % (acc.get("display_name") or buyin_id))
                return
            ctx = None
            try:
                ctx, page = await self.browsers.open_context(buyin_id)
                client = BuyinClient(page, ctx, job.log, account_id=buyin_id)
                await client.ensure_login(cancel=job.cancel, interactive=False)
                job.set(progress=20)
                try:
                    await self.browsers.warmup(page, config.BUYIN_HOME, job.log)
                except Exception:
                    pass
                ok = await client.goto_picking_hall(cancel=job.cancel)
                job.log("进入选品广场：%s" % ("成功" if ok else "可能没进到（继续试）"))
                job.set(progress=40)
                # 挂上请求体采集 + 商品接口截获
                try:
                    client._attach_products_capture()
                except Exception as exc:
                    job.log("挂采集失败：%s" % str(exc)[:80])
                # 点一次类目（默认「服饰内衣」），触发 material_list
                clicked = False
                got_req = False
                for word in ("服饰内衣", "服装", "女装"):
                    try:
                        if await client._click_text_option(word):
                            clicked = True
                            job.log("已点类目：%s" % word)
                    except Exception:
                        pass
                    # 点完等 6 秒看有没有请求进来；没有就换下一个词
                    for _ in range(6):
                        if job.cancel.is_set():
                            raise Stopped()
                        if getattr(client, "_last_material_req", None):
                            got_req = True
                            break
                        await asyncio.sleep(1.0)
                    if got_req:
                        break
                if not clicked:
                    job.log("⚠ 没点到类目 —— 看窗口里是不是已经停在某个列表页")
                    try:
                        await page.mouse.wheel(0, 1200)
                    except Exception:
                        pass
                job.set(progress=65)
                # 再给它 15 秒（有时候类目点了、接口回得慢）
                for _ in range(15):
                    if job.cancel.is_set():
                        raise Stopped()
                    if getattr(client, "_last_material_req", None):
                        got_req = True
                        break
                    await asyncio.sleep(1.0)
                if not got_req:
                    raise ValueError(
                        "没采到 material_list 请求。把百应窗口切到前面，"
                        "手动点一下「服饰内衣」或翻一下列表，再点一次「采集接口」。")
                job.set(progress=85)
                res = buyin_search.ensure_template_from_dump()
                if not res.get("ok"):
                    raise ValueError(res.get("error") or "模板保存失败")
                fields = res.get("fields") or {}
                job.log("✅ 接口模板已保存：%s" % res.get("template"))
                job.log("  接口：%s" % str(res.get("url") or "")[:120])
                job.log("  识别到的字段：%s"
                        % ("、".join("%s=%s" % (k, v) for k, v in fields.items())
                           or "（一个都没识别到）"))
                if not res.get("has_keyword"):
                    job.log("  ⚠ 没识别到关键词字段 —— 自动抓取可能只能走近似模式，"
                            "把这段日志发给开发者看")
                job.result = res
                job.set(status="success", progress=100,
                        message="接口参数已采集（%d 个字段）" % len(fields))
            except Stopped:
                job.set(status="stopped", message="已停止")
            except Exception as exc:
                job.set(status="failed", message=str(exc)[:200])
                job.log("❌ 采集失败：%s" % str(exc)[:200])
            finally:
                job.finished_at = time.time()
                try:
                    await self.browsers.close_context(buyin_id, force=True)
                except Exception:
                    pass

    # ---------------------------------------------------------------- 选品抓取
    def start_workbench_pick(self, req: Dict[str, Any],
                             source: str = "manual") -> Dict[str, Any]:
        """工作台选品区的「自动抓取」（接口优先，失败降级近似）。"""
        keyword = str((req or {}).get("keyword") or "").strip()
        if not keyword:
            raise ValueError("先填要选的关键词")
        try:
            count = int((req or {}).get("count") or 20)
        except Exception:
            count = 20
        count = max(1, min(100, count))
        buyin_id = self._wb_pick_buyin((req or {}).get("buyin_account_id") or "")
        if not buyin_id:
            raise ValueError("没有可用的百应号（先在账号库登录一个百应号）")
        job = self._new_job(kind="wb_pick", nickname="工作台选品：%s" % keyword[:12])
        job.account_id = buyin_id
        job.source = source
        job.set(status="pending", progress=0, message="等待开始")
        _cond = []
        try:
            _p1 = float((req or {}).get("price_min") or 0)
            _p2 = float((req or {}).get("price_max") or 0)
            _s1 = float((req or {}).get("sales_min") or 0)
            if _p1 and _p2:
                _cond.append("售价 %g~%g 元" % (_p1, _p2))
            elif _p1:
                _cond.append("售价 ≥%g 元" % _p1)
            elif _p2:
                _cond.append("售价 ≤%g 元" % _p2)
            if _s1:
                _cond.append("月销 ≥%g" % _s1)
        except Exception:
            pass
        job.log("工作台选品：关键词「%s」，要 %d 个（接口优先）" % (keyword, count))
        job.log("筛选条件：%s" % ("；".join(_cond) if _cond else "不限"))
        try:
            job.rerun_payload = {"type": "pick", "req": dict(req or {})}
        except Exception:
            pass
        self.runner.submit_task(self._run_workbench_pick(job, dict(req or {})), job.id)
        return job.to_dict()

    async def _run_workbench_pick(self, job: Job, req: Dict[str, Any]) -> None:
        from core import buyin_search, pickcart, picks as picks_store
        from core import workbench as _wb
        from core.buyin import BuyinCancelled, BuyinClient, BuyinError

        async with self._browser_slot(job):
            job.set(status="running", progress=3)
            keyword = str(req.get("keyword") or "").strip()
            try:
                count = max(1, min(100, int(req.get("count") or 20)))
            except Exception:
                count = 20
            try:
                pmin = float(req.get("price_min") or 0)
                pmax = float(req.get("price_max") or 0)
                smin = float(req.get("sales_min") or 0)
            except Exception:
                pmin = pmax = smin = 0.0
            first_buyin = self._wb_pick_buyin(req.get("buyin_account_id") or "")
            if not first_buyin:
                job.set(status="failed", message="没有可用的百应号")
                return
            # ★ 2026-11-17：账号库里状态写着 ready、实际登录过期的号不少。
            #   自动抓取时**自动往后换一个**，别让用户以为"抓取坏了"。
            cands = [first_buyin]
            try:
                for a in (store.list_accounts(role="buyin") or []):
                    aid = str(a.get("id") or "")
                    if aid and aid not in cands and not self._wb_bad_status(a):
                        cands.append(aid)
            except Exception:
                pass
            cands = cands[:5]
            names = self._wb_names()
            ctx = None
            client = None
            used_id = first_buyin
            items: List[Dict[str, Any]] = []
            approx = False
            reason = ""
            buyin_id = first_buyin
            _cool: Dict[str, int] = {}
            try:
                for cand in cands:
                    if job.cancel.is_set():
                        raise Stopped()
                    # ★ 被风控过的号先冷一会儿，别越试越久
                    _left_s = 0
                    try:
                        _left_s = int(_wb.cooldown_left(cand))
                    except Exception:
                        _left_s = 0
                    if _left_s > 0:
                        _cool[cand] = _left_s
                        job.log("百应号「%s」在风控冷却中（还要 %d 分钟），跳过"
                                % (names.get(cand, cand), max(1, _left_s // 60)))
                        continue
                    try:
                        ctx2, page2 = await self.browsers.open_context(cand)
                    except Exception as exc:
                        job.log("百应号「%s」打不开：%s"
                                % (names.get(cand, cand), str(exc)[:60]))
                        continue
                    c2 = BuyinClient(page2, ctx2, job.log, account_id=cand)
                    try:
                        await c2.ensure_login(cancel=job.cancel, interactive=False)
                    except Exception as exc:
                        job.log("百应号「%s」登录态不可用（%s），自动换下一个…"
                                % (names.get(cand, cand), str(exc)[:50]))
                        try:
                            await self.browsers.close_context(cand, force=True)
                        except Exception:
                            pass
                        continue
                    ctx, client, used_id = ctx2, c2, cand
                    break
                if client is None:
                    if _cool:
                        _wait_min = max(1, min(_cool.values()) // 60)
                        raise ValueError(
                            "可用的百应号都在风控冷却中（最快还要 %d 分钟）；"
                            "等一会儿再抓，或换一个已登录的百应号" % _wait_min)
                    raise ValueError(
                        "几个百应号的登录态都失效了 —— 到「账号库」重新扫码一个百应号再试")
                buyin_id = used_id
                job.account_id = used_id
                acc = store.get_account(used_id) or {}
                job.log("用百应号：%s（自动挑到已登录的）"
                        % (acc.get("display_name") or used_id))
                page = client.page
                job.set(progress=10)
                try:
                    await self.browsers.warmup(page, config.BUYIN_HOME, job.log)
                except Exception:
                    pass
                await client.goto_picking_hall(cancel=job.cancel)

                # ---- ① 页面搜索 + 只收接口响应（关键词精确） ----
                job.set(progress=20, message="关键词搜索中…")
                res = await buyin_search.precise_search(
                    client, keyword, count=count,
                    price_min=pmin, price_max=pmax, sales_min=smin,
                    log=job.log, cancel=job.cancel)
                if res.get("ok"):
                    items = res.get("items") or []
                elif res.get("filtered_empty"):
                    # ★ 搜到了、只是被你填的价格/月销筛空了 —— 直接报清楚，
                    #   不要再退回类目抓法（那样只会多等一分钟，还是 0 个）
                    job.log("⚠ %s" % (res.get("reason") or "按筛选条件筛完是 0 个"))
                    raise ValueError(res.get("reason")
                                     or "按你填的价格/月销条件筛完是 0 个，放宽后再抓")
                elif ("11001" in str(res.get("reason") or "")
                      or "风控" in str(res.get("reason") or "")):
                    # ★ 被百应风控时别退回类目抓法：类目请求同样会被拦，
                    #   只会多等一分钟，还容易把推荐流当成结果。
                    raise ValueError(str(res.get("reason") or "百应风控，稍后再试"))
                else:
                    reason = str(res.get("reason") or "")
                    job.log("⚠ 关键词精确搜索没成：%s" % reason)
                    job.log("  → 退回老的「类目 + 页面」抓法（本次结果属于**近似**）")
                    approx = True
                    job.set(progress=35, message="近似抓取中…")
                    try:
                        items = await client.search(
                            keyword, limit=count, cancel=job.cancel,
                            min_price=pmin, max_price=pmax, min_sales=smin,
                            sort_by="sales")
                    except BuyinCancelled:
                        raise
                    except BuyinError as exc:
                        raise ValueError("近似抓取也失败了：%s" % str(exc)[:160])
                    if not items and (pmin or pmax or smin):
                        raise ValueError(
                            "近似抓法也抓到了商品，但按「售价 %s~%s／月销≥%s」筛完是 0 个；"
                            "把条件放宽或清空再抓"
                            % (int(pmin) if pmin else "不限",
                               int(pmax) if pmax else "不限",
                               int(smin) if smin else "不限"))
                if not items:
                    raise ValueError("一个商品都没抓到（接口和页面两条路都空）")
                job.set(progress=60, message="下载商品图…")

                # ---- ② 商品图落本地（百应图有防盗链，界面直接用会 403） ----
                picks_store.ensure_dirs()
                for i, it in enumerate(items[:count]):
                    if job.cancel.is_set():
                        break
                    img = str(it.get("image") or "")
                    if img and os.path.isfile(img):
                        continue
                    src = str(it.get("image_url") or "")
                    if not src.startswith("http"):
                        continue
                    try:
                        raw = await client._download_url(src)
                        if not raw:
                            continue
                        nm = "wb_%s_%s.jpg" % (time.strftime("%H%M%S"),
                                               str(it.get("product_id") or i)[-8:])
                        fp = picks_store.IMG_DIR / nm
                        fp.write_bytes(raw)
                        it["image"] = str(fp)
                    except Exception:
                        pass
                job.set(progress=85)

                title = "%s ¥%s~%s 月销≥%s ×%d" % (
                    keyword,
                    int(pmin) if pmin else "0",
                    int(pmax) if pmax else "不限",
                    int(smin) if smin else "不限",
                    len(items))
                meta = {
                    "source": "approx" if approx else "ui",
                    "keyword": keyword,
                    "price_min": pmin, "price_max": pmax, "sales_min": smin,
                    "approx": bool(approx),
                    "reason": reason,
                    "buyin": buyin_id,
                    "created_at": time.time(),
                }
                st = pickcart.add_set(title, items[:count],
                                      account=acc.get("display_name") or buyin_id,
                                      meta=meta)
                job.result = {"set_id": st.get("id"), "count": len(st.get("items") or []),
                              "approx": bool(approx), "reason": reason,
                              "title": st.get("title")}
                job.log("✅ 已入池：%s（%d 个，%s）"
                        % (st.get("title"), len(st.get("items") or []),
                           "近似" if approx else "关键词精确+销量排序"))
                job.set(status="success", progress=100,
                        message="抓到 %d 个商品%s"
                                % (len(st.get("items") or []),
                                   "（近似结果）" if approx else "（按销量排序）"))
            except (BuyinCancelled, Stopped):
                job.set(status="stopped", message="已停止")
            except Exception as exc:
                _emsg = str(exc)
                # ★ 风控（11001）：把这个百应号记入冷却，10 分钟内不再拿它试
                if "11001" in _emsg and used_id:
                    try:
                        _wb.set_cooldown(used_id, _wb.COOLDOWN_SECONDS)
                        job.log("已把百应号「%s」记入风控冷却（约 %d 分钟），"
                                "避免越试越久" % (names.get(used_id, used_id),
                                                 max(1, _wb.COOLDOWN_SECONDS // 60)))
                    except Exception:
                        pass
                job.set(status="failed", message=_emsg[:200])
                job.log("❌ 工作台选品失败：%s" % _emsg[:200])
            finally:
                job.finished_at = time.time()
                try:
                    await self.browsers.close_context(buyin_id, force=True)
                except Exception:
                    pass

    # ---------------------------------------------------------------- 一键工作
    def _wb_item_key(self, it: Dict[str, Any], idx: int) -> str:
        pid = str(it.get("product_id") or "").strip()
        if pid:
            return pid
        u = str(it.get("url") or "").strip()
        if u:
            return "url:" + u
        return "i:%d" % idx

    def _wb_plan(self, req: Dict[str, Any]) -> Dict[str, Any]:
        """
        一键工作的**预检 + 分配**（不创建任务）。

        返回 {ok, errors, warnings, tasks, need_doubao, free_doubao, ...}
        任何"不够"都进 errors，调用方直接拦下。
        """
        import random as _random

        from core import pickcart, workbench as _wb

        try:
            from core import doubaoquota
        except Exception:
            doubaoquota = None

        req = req or {}
        errors: List[str] = []
        warnings: List[str] = []
        names = self._wb_names()

        # ---- 账号 ----
        acc_ids: List[str] = []
        for x in (req.get("account_ids") or []):
            x = str(x or "").strip()
            if x and x not in acc_ids:
                acc_ids.append(x)
        if not acc_ids:
            errors.append("先在左边勾选发布账号")
        pub_ids = set()
        try:
            pub_ids = {str(a.get("id")) for a in
                       (store.list_accounts(role="publish") or [])}
        except Exception:
            pass
        for x in list(acc_ids):
            if pub_ids and x not in pub_ids:
                acc_ids.remove(x)
                errors.append("账号 %s 不是发布号，已跳过" % x)

        st = _wb.settings()
        run_all = bool(req.get("run_all", st.get("run_all_presets", True)))
        scope = str(req.get("scope") or st.get("selection_scope") or "global")
        preset_sel = req.get("preset_ids") or {}   # {acc: [pid,...]}

        # ---- 每个账号的任务 ----
        tasks: List[Dict[str, Any]] = []
        for aid in acc_ids:
            presets = _wb.presets_of(aid)
            if not presets:
                errors.append("「%s」还没有引用任何预设"
                              % names.get(aid, aid))
                continue
            if not run_all:
                _has_key = (aid in preset_sel) or (str(aid) in preset_sel)
                want = preset_sel.get(aid) or preset_sel.get(str(aid)) or []
                want = [str(x) for x in want]
                if _has_key:
                    # ★ 明确传了（哪怕是空列表）就按它来 —— 空=一个都没勾，直接拦下
                    if not want:
                        errors.append("「%s」一个预设都没勾" % names.get(aid, aid))
                        continue
                    presets = [p for p in presets
                               if str(p.get("id")) in want]
                    if not presets:
                        errors.append("「%s」勾的预设已经不存在了"
                                      % names.get(aid, aid))
                        continue
                else:
                    presets = presets[:1]
            pool_id = str((_wb.sel_of(aid) or {}).get("pool") or "")
            pool = pickcart.get(pool_id) if pool_id else None
            if not pool:
                errors.append("「%s」还没选选品池子" % names.get(aid, aid))
                continue
            raw_items = list(pool.get("items") or [])
            if not raw_items:
                errors.append("池子「%s」里没有商品" % (pool.get("title") or pool_id))
                continue
            keyed = []
            for i, it in enumerate(raw_items):
                k = self._wb_item_key(it, i)
                keyed.append((k, it))
            checked = _wb.effective_checked(aid, pool_id)
            if checked:
                cmap = {k: it for k, it in keyed}
                use = [(k, cmap[k]) for k in checked if k in cmap]
                if not use:
                    # 全局勾选的是**另一个池子**的商品 → 这个池子按全部处理，
                    # 并明确说出来（不然会莫名其妙"一个都没勾"）
                    use = list(keyed)
                    warnings.append("「%s」勾选的商品不在池子「%s」里，"
                                    "已按这个池子的全部商品处理"
                                    % (names.get(aid, aid),
                                       pool.get("title") or pool_id))
            else:
                use = list(keyed)
            if not use:
                errors.append("池子「%s」里一个商品都没勾"
                              % (pool.get("title") or pool_id))
                continue
            for p in presets:
                g = p.get("group") or {}
                try:
                    cnt = max(1, min(20, int(g.get("count") or 1)))
                except Exception:
                    cnt = 1
                tasks.append({
                    "account_id": aid,
                    "account_name": names.get(aid, aid),
                    "preset_id": str(p.get("id") or ""),
                    "preset_name": str(p.get("name") or "预设"),
                    "group": g,
                    "count": cnt,
                    "pool_id": pool_id,
                    "pool_title": pool.get("title") or pool_id,
                    "target_douyin": str(p.get("target_douyin") or ""),
                    "caption_lib": str(p.get("caption_lib") or ""),
                    "tag_lib": str(p.get("tag_lib") or ""),
                    "_avail": use,
                })

        if not tasks and not errors:
            errors.append("没有可执行的任务")

        # ---- 商品分配（同一池子不重复，不够才复用） ----
        used_global: set = set()
        cursor: Dict[str, int] = {}
        for t in tasks:
            avail = t["_avail"]
            n = t["count"]
            picked: List[Dict[str, Any]] = []
            tries = 0
            while len(picked) < n and tries < max(4, len(avail) * 3):
                seq = avail
                if scope == "global" and len(used_global) < len(avail):
                    seq = [(k, it) for (k, it) in avail if k not in used_global]
                if not seq:
                    seq = avail
                c = cursor.get(t["account_id"], 0) % len(seq)
                cursor[t["account_id"]] = c + 1
                k, it = seq[c]
                picked.append(it)
                used_global.add(k)
                tries += 1
            t["items"] = picked
            if len(picked) < n:
                warnings.append("「%s · %s」只分到 %d 个商品（要 %d 个）"
                                % (t["account_name"], t["preset_name"],
                                   len(picked), n))
            t.pop("_avail", None)
        for t in tasks:
            t["count_eff"] = len(t["items"])
            _g = t.get("group") or {}
            # 这个任务到底需不需要抖音号：只有勾了 FFmpeg 优化，
            # 并且真的要用链接/目标号取音频时才需要
            t["need_douyin"] = bool(
                _g.get("opt_on")
                and (str(_g.get("opt_link") or "").strip()
                     or str(_g.get("target_douyin") or t.get("target_douyin") or "").strip()))

        # ★ 口播文案：TTS 没配 Key 时**直接拦下**，别让用户以为口播会生效
        _tts_tasks = [t for t in tasks
                      if str((t.get("group") or {}).get("tts_text") or "").strip()]
        if _tts_tasks and not self._wb_tts_ready():
            errors.append(
                "有 %d 个任务填了口播文案，但语音合成没启用或没配 Key"
                "（设置 → 语音合成）。要么先配好 Key，要么把口播文案清空再开始"
                % len(_tts_tasks))
        # 没勾 FFmpeg 优化时，目标号/音频链接本来就不会用 —— 说清楚，避免误会
        _opt_off_target = [
            t for t in tasks
            if (t.get("group") or {}).get("opt_on") is False
            and str((t.get("group") or {}).get("target_douyin") or
                    t.get("target_douyin") or "").strip()]
        if _opt_off_target:
            warnings.append(
                "有 %d 个预设没勾「FFmpeg 优化」，目标抖音号不会用来取音频"
                % len(_opt_off_target))

        # ---- 豆包号（按额度分配） / 抖音号（不够就拦下） ----
        need = len(tasks)
        try:
            db = [a for a in (store.list_accounts(role="doubao") or [])
                  if not self._wb_bad_status(a)]
        except Exception:
            db = []
        # 每个任务要生成几条 = 分到几个商品（一个商品一条视频）
        for _t in tasks:
            try:
                _t["need_gen"] = max(0, int(_t.get("count_eff") or 0))
            except Exception:
                _t["need_gen"] = 0
        need_gen = sum(t.get("need_gen") or 0 for t in tasks)

        db_left: Dict[str, int] = {}
        for a in db:
            aid = str(a.get("id") or "")
            if not aid:
                continue
            left = 999
            if doubaoquota is not None:
                try:
                    left = int(doubaoquota.left(aid))
                except Exception:
                    left = 999
            db_left[aid] = left
        free_gen = sum(db_left.values())

        # ★ 贪心：需求大的任务先分；必须找到"剩余额度 ≥ 这个任务要做的条数"的号。
        #   以前只判断 left>0 —— 一个剩 1 次的号分到 5 条的任务，会跑到一半断掉。
        _order = sorted(range(len(tasks)), key=lambda i: -(tasks[i].get("need_gen") or 0))
        used_db: set = set()
        for _i in _order:
            t = tasks[_i]
            ng = int(t.get("need_gen") or 0)
            cand = [(aid, left) for aid, left in db_left.items()
                    if aid not in used_db and left >= ng]
            if not cand:
                # 额度不够就**不分**这个号，留给最后统一报"额度不够"
                continue
            # 够用的里面挑额度最紧的（把大额度留给后面需求更大的任务）
            cand.sort(key=lambda x: x[1])
            aid, left = cand[0]
            used_db.add(aid)
            t["doubao_id"] = aid
            t["doubao_name"] = names.get(aid, aid)
            t["doubao_left"] = left
        for t in tasks:
            if not t.get("doubao_name"):
                t["doubao_name"] = ""
            if not t.get("douyin_name"):
                t["douyin_name"] = ""

        if need and any(not t.get("doubao_id") for t in tasks):
            _short = [t for t in tasks if not t.get("doubao_id")]
            _best = max(db_left.values()) if db_left else 0
            errors.append(
                "豆包额度不够：这次一共要生成 %d 条，现在可用 %d 次；"
                "有 %d 个任务分不到额度够的豆包号（例如「%s · %s」要做 %d 条，"
                "但剩余额度最多的号也只有 %d 次）。少做几个商品、少勾几个预设，"
                "或等豆包额度重置"
                % (need_gen, free_gen, len(_short),
                   _short[0].get("account_name"), _short[0].get("preset_name"),
                   _short[0].get("need_gen") or 0, _best))

        try:
            dy = [a for a in (store.list_accounts(role="douyin") or [])
                  if not self._wb_bad_status(a)]
        except Exception:
            dy = []

        _dy_tasks = [t for t in tasks if t.get("need_douyin")]
        need_dy = len(_dy_tasks)
        if need_dy and len(dy) < need_dy:
            errors.append("抖音号不够：这次有 %d 个预设要取目标号/链接音频，"
                          "现在只有 %d 个可用。少勾几个账号/预设，"
                          "或先到账号库补抖音号"
                          % (need_dy, len(dy)))

        dy_pick = list(dy)
        _random.shuffle(dy_pick)
        for i, t in enumerate(_dy_tasks):
            if i < len(dy_pick):
                t["douyin_id"] = str(dy_pick[i].get("id"))
                t["douyin_name"] = (dy_pick[i].get("display_name")
                                    or dy_pick[i].get("nickname") or t["douyin_id"])
        for t in tasks:
            if not t.get("douyin_id"):
                t["douyin_id"] = ""
                t["douyin_name"] = ""

        return {
            "ok": not errors,
            "errors": errors,
            "warnings": warnings,
            "tasks": tasks,
            "task_n": need,
            "need_doubao": need,
            "free_doubao": sum(1 for v in db_left.values() if v > 0),
            "need_gen": need_gen, "free_gen": free_gen,
            "need_douyin": need_dy, "free_douyin": len(dy),
            "run_all": run_all, "scope": scope,
            "buyin_account_id": self._wb_pick_buyin(req.get("buyin_account_id") or ""),
        }

    def start_workbench_run(self, req: Dict[str, Any],
                            source: str = "workbench") -> Dict[str, Any]:
        """一键工作：按计划给每个「账号 × 预设」起一个独立任务。"""
        plan = self._wb_plan(req)
        if not plan.get("ok"):
            raise ValueError("；".join(plan.get("errors") or ["预检没通过"]))
        if not plan.get("tasks"):
            raise ValueError("没有可执行的任务")

        buyin_id = plan.get("buyin_account_id") or ""
        jobs_out = []
        for t in plan["tasks"]:
            group = dict(t.get("group") or {})
            group.update({
                "doubao": t.get("doubao_id") or "",
                "publish": t.get("account_id") or "",
                "douyin_web": t.get("douyin_id") or "",
                "target_douyin": t.get("target_douyin") or "",
                "caption_lib": t.get("caption_lib") or "",
                "tag_lib": t.get("tag_lib") or "",
                "preset_id": t.get("preset_id") or "",
                "preset_name": t.get("preset_name") or "",
                "count": max(1, int(t.get("count_eff") or 1)),
            })
            job = self._new_job(
                kind="workbench",
                nickname="工作台 · %s · %s" % (t.get("account_name"),
                                              t.get("preset_name")))
            job.source = source
            job.account_id = t.get("account_id") or ""
            job.set(status="pending", progress=0, message="等待开始")
            job.log("【工作台】发布号：%s" % t.get("account_name"))
            job.log("【工作台】预设：%s（%d 个商品，池子：%s）"
                    % (t.get("preset_name"), len(t.get("items") or []),
                       t.get("pool_title")))
            job.log("【工作台】豆包号：%s ｜ 抖音号：%s"
                    % (t.get("doubao_name"), t.get("douyin_name")))
            job.log("【工作台】做完先存审核台，不自动发布")
            sub = {
                "set_id": t.get("pool_id") or "",
                "groups": [group],
                "group_no": 1,
                "group_total": 1,
                "_pool_override": list(t.get("items") or []),
                "target_douyin": t.get("target_douyin") or "",
                "review_mode": True,
                "buyin_account_id": buyin_id,
                "schedule_on": False,
                "alt_cart": False,
                "serial_mode": 0,
                "gap_minutes": 0,
                "start_hour": 9,
                "end_hour": 18,
            }
            try:
                import copy as _copy
                job.rerun_payload = {"type": "workbench_task",
                                     "sub": _copy.deepcopy(sub)}
            except Exception:
                pass
            self.runner.submit_task(self._run_workbench_task(job, sub), job.id)
            jobs_out.append(job.to_dict())
        return {"ok": True, "jobs": jobs_out, "task_n": len(jobs_out),
                "warnings": plan.get("warnings") or [],
                "message": "已开始 %d 个任务" % len(jobs_out)}

    def rerun_job(self, job_id: str) -> Dict[str, Any]:
        """
        重跑一个**失败 / 已停止**的工作台任务（只重跑它，不影响别的任务）。

        为什么只允许失败/停止：成功的任务重跑会重复产出视频，容易误点。
        参数从 job.rerun_payload 里取（创建任务时就存了一份）。
        """
        import copy as _copy

        j = self.get(str(job_id or ""))
        if j is None:
            raise ValueError("任务不存在（可能已经被清掉了）")
        if j.status not in ("failed", "stopped"):
            raise ValueError("只有「失败 / 已停止」的任务可以重跑")
        p = getattr(j, "rerun_payload", None)
        if not isinstance(p, dict) or not p.get("type"):
            raise ValueError("这个任务没有记录重跑参数")
        typ = str(p.get("type"))
        if typ == "workbench_task":
            sub = _copy.deepcopy(p.get("sub") or {})
            if not sub.get("groups") or not sub.get("_pool_override"):
                raise ValueError("重跑参数不完整（商品或预设丢了）")
            job = self._new_job(kind="workbench",
                                nickname="重跑 · " + (j.nickname or "工作台任务"))
            job.source = "workbench"
            job.account_id = j.account_id
            job.set(status="pending", progress=0, message="等待开始")
            job.log("重跑上一个任务：%s" % (j.nickname or j.id))
            job.log("上次结束：%s ｜ %s" % (j.message or "—", j.status))
            try:
                job.rerun_payload = {"type": "workbench_task",
                                     "sub": _copy.deepcopy(sub)}
            except Exception:
                pass
            self.runner.submit_task(self._run_workbench_task(job, sub), job.id)
            return job.to_dict()
        if typ == "pick":
            return self.start_workbench_pick(p.get("req") or {}, source="workbench")
        if typ == "probe":
            return self.start_workbench_probe(p.get("req") or {}, source="workbench")
        if typ == "cart":
            return self.start_pickcart_scrape(p.get("req") or {}, source="workbench")
        raise ValueError("不支持重跑这种任务")

    def _wb_gate(self):
        """工作台自己的并发上限（0/不填 = 不额外限制，沿用全局浏览器闸）。"""
        try:
            from core import workbench as _wb
            n = int((_wb.settings() or {}).get("max_concurrent") or 0)
        except Exception:
            n = 0
        if n <= 0:
            return None
        loop = asyncio.get_running_loop()
        gate = getattr(self, "_wb_gate_obj", None)
        if (gate is None or getattr(self, "_wb_gate_loop", None) is not loop
                or getattr(self, "_wb_gate_n", 0) != n):
            gate = asyncio.Semaphore(n)
            self._wb_gate_obj = gate
            self._wb_gate_loop = loop
            self._wb_gate_n = n
        return gate

    async def _run_workbench_task(self, job: Job, sub: Dict[str, Any]) -> None:
        gate = self._wb_gate()
        try:
            if gate is None:
                await self._run_pickcart_run(job, sub)
            else:
                async with gate:
                    await self._run_pickcart_run(job, sub)
        except Exception as exc:
            job.set(status="failed", message=str(exc)[:200])
            job.log("❌ 工作台任务失败：%s" % str(exc)[:200])

    # ======================================================================
    # 批量一键成片：选品页勾选多个商品 → 一个发布号顺序发完
    # ======================================================================
    @staticmethod
    def _pid_from_url(url: str) -> str:
        """从商品链接里抠出商品 ID（haohuo / 抖音小店都适用）。"""
        import re as _re

        u = str(url or "")
        m = _re.search(r"[?&]id=(\d{6,})", u)
        if m:
            return m.group(1)
        m = _re.search(r"/product/(\d{6,})", u)
        return m.group(1) if m else ""

    def start_picks_batch(self, req: Dict[str, Any],
                          source: str = "manual") -> Dict[str, Any]:
        """选品页勾选多个商品，交给一组账号**顺序**发完。"""
        items = req.get("items") or []
        if not isinstance(items, list) or not items:
            raise ValueError("没有勾选任何商品")
        clean = []
        for it in items:
            if not isinstance(it, dict):
                continue
            u = str(it.get("url") or "").strip()
            if not u:
                continue
            clean.append({"url": u,
                          "title": str(it.get("title") or "").strip(),
                          "image": str(it.get("image") or "").strip()})
        if not clean:
            raise ValueError("勾选的商品里没有可用的链接")
        if len(clean) > 20:
            raise ValueError("一次最多 20 个商品（豆包一天次数有限）")

        job = self._new_job(kind="pipeline", nickname="批量一键成片")
        job.source = source
        job.set(status="pending", progress=0, message="等待开始")
        job.log("已提交批量一键成片：共 %d 个商品，一个发完再发下一个"
                % len(clean))
        payload = dict(req)
        payload["items"] = clean
        self.runner.submit_task(self._run_picks_batch(job, payload), job.id)
        return job.to_dict()

    async def _run_picks_batch(self, job: Job, req: Dict[str, Any]) -> None:
        from core import doubaoquota
        from core import store

        items = req.get("items") or []
        pub = (req.get("publish_account_id") or "").strip()
        buy = (req.get("buyin_account_id") or "").strip()
        dbao = (req.get("doubao_account_id") or "").strip()
        dyw = (req.get("douyin_web_account_id") or "").strip()
        cart = bool(req.get("cart"))
        ok_n = skip_n = fail_n = 0
        fails = []
        # ---------- 预检（在抢浏览器槽之前做，报错更快）----------
        try:
            if not pub:
                raise ValueError("要先选一个发布号")
        except ValueError as _ve:
            job.set(status="failed", message=str(_ve))
            job.log("批量一键成片失败：%s" % _ve)
            return
        async with self._browser_slot(job):
            job.set(status="running", progress=2)
            try:
                if not pub:
                    raise ValueError("要先选一个发布号")
                _pa = store.get_account(pub) or {}
                _pst = str(_pa.get("status") or "")
                if _pst in ("need_login", "expired", "login_expired"):
                    raise ValueError("发布号「%s」还没登录（%s）"
                                     % (_pa.get("display_name") or pub, _pst))
                _left = 99
                if dbao:
                    _qi = doubaoquota.info(dbao)
                    _left = int(_qi.get("left") or 0)
                    job.log("豆包号今日还能生成 %d 次；本次需要 %d 次"
                            % (_left, len(items)))
                    if _left <= 0:
                        raise ValueError("这个豆包号今天的生成次数已经用完了")
                job.log("发布号：%s | 购物车：%s"
                        % (_pa.get("display_name") or pub,
                           "挂" if cart else "不挂"))

                for idx, it in enumerate(items, 1):
                    if job.cancel.is_set():
                        raise Stopped()
                    job.set(progress=min(96, 2 + int(94 * (idx - 1) / max(1, len(items)))))
                    job.log("")
                    job.log("=== 商品 %d/%d：%s ==="
                            % (idx, len(items), (it.get("title") or it["url"])[:40]))
                    job.log("  链接：%s" % it["url"][:100])
                    pid = self._pid_from_url(it["url"])
                    if pid and self._fp_is_done(pub, pid):
                        job.log("  ⏭ 这个发布号已经发过这个商品了，跳过")
                        skip_n += 1
                        continue
                    if dbao and _left <= 0:
                        job.log("  ⛔ 豆包额度已用完，剩下的商品先不发")
                        skip_n += len(items) - idx + 1
                        break

                    job.log("  这个商品挂购物车用的链接：%s" % it["url"][:90])
                    # ★ 用户反馈（2026-10-28）：批量发时豆包只收到商品图，
                    #   脸图和背景图没传过去 —— 这里补上
                    _face = (req.get("face_image") or "").strip()
                    _bg = (req.get("bg_image") or "").strip()
                    _parts = []
                    if _face:
                        _parts.append("脸")
                    _parts.append("商品")
                    if _bg:
                        _parts.append("背景")
                    job.log("  发给豆包 %d 张图：%s"
                            % (len(_parts), " + ".join(_parts)))
                    sub = {
                        "url": it["url"],
                        "product_image": it.get("image") or "",
                        "face_image": _face,
                        "bg_image": _bg,
                        "opt_link": (req.get("opt_link") or "").strip(),
                        "use_desc": bool(req.get("use_desc")),
                        "music": req.get("music") or "",
                        "music_file": req.get("music_file") or "",
                        "music_hot": bool(req.get("music_hot")),
                        "prompt": (req.get("prompt") or "").strip(),
                        "tags": req.get("tags") or [],
                        "caption": (req.get("caption") or "").strip(),
                        "publish_account_ids": [pub],
                        "publish_account_id": pub,
                        "buyin_account_id": buy,
                        "doubao_account_id": dbao,
                        "douyin_web_account_id": dyw,
                        "cart": cart,
                        "cart_short_title": (req.get("cart_short_title") or "").strip()[:10],
                        "declare_ai": (req.get("declare_ai") is not False),
                        "video_seconds": float(req.get("video_seconds") or 0),
                        "opt_target_seconds": float(req.get("opt_target_seconds") or 0),
                        "schedule_hours": 0.0,
                    }
                    _st0 = str(getattr(job, "status", "") or "")
                    try:
                        await self._pipeline_core(job, sub)
                        _ok = (str(getattr(job, "status", "") or "") == "success")
                    except DoubaoQuotaExceeded as qe:
                        job.log("⛔ 豆包额度用尽（%s），剩下的先不发" % str(qe)[:60])
                        fail_n += 1
                        fails.append((it.get("title") or it["url"], "豆包额度用尽"))
                        break
                    except SkipWork as sk:
                        job.log("  ⏭ 跳过这个商品：%s" % str(sk)[:80])
                        skip_n += 1
                        continue
                    except Stopped:
                        raise
                    except Exception as exc:
                        job.log("  ❌ 这个商品失败：%s" % str(exc)[:100])
                        _ok = False
                    if not _ok:
                        try:
                            job.set(status=_st0 or "running")
                        except Exception:
                            pass
                        fail_n += 1
                        fails.append((it.get("title") or it["url"],
                                      (job.message or "失败")[:60]))
                        job.log("  ➡ 跳过这个商品，继续下一个")
                        continue
                    ok_n += 1
                    if dbao:
                        try:
                            _left = int(doubaoquota.info(dbao).get("left") or 0)
                        except Exception:
                            _left = max(0, _left - 1)
                    if pid:
                        try:
                            self._fp_mark_done(pub, pid)
                        except Exception:
                            pass
                    job.log("  ✅ 已发布（累计成功 %d 个）" % ok_n)
                    # ★ 批量间隔：不是最后一个就等 N 小时（最少 1）
                    try:
                        _gap_h = float(req.get("schedule_hours") or 0)
                    except Exception:
                        _gap_h = 0.0
                    if _gap_h > 0 and idx < len(items):
                        _gap_h = max(1.0, _gap_h)
                        import time as _t2
                        _end = _t2.time() + _gap_h * 3600.0
                        job.log("⏳ 商品间隔：第 %d 个已发布，等 %g 小时后发第 %d 个"
                                "（预计 %s）"
                                % (idx, _gap_h, idx + 1,
                                   _t2.strftime("%m-%d %H:%M",
                                                _t2.localtime(_end))))
                        job.log("   ⚠ 等待期间**不要关闭软件**（关了就不等了）")
                        # ★ 只关自己的窗口（别影响到别的分组）
                        await self._close_windows_except(
                            owned=[], log=job.log, note="")
                        while True:
                            if job.cancel.is_set():
                                raise Stopped()
                            _left = _end - _t2.time()
                            if _left <= 0:
                                break
                            await asyncio.sleep(min(5.0, _left))
                        job.log("⏳ 等待结束，开始发第 %d 个商品" % (idx + 1))

                # ---------- 汇总 ----------
                job.log("")
                job.log("======== 批量完成 ========")
                job.log("成功 %d 个 ｜ 跳过 %d 个 ｜ 失败 %d 个（共 %d 个）"
                        % (ok_n, skip_n, fail_n, len(items)))
                for _t, _why in fails[:8]:
                    job.log("   ❌ %s —— %s" % (_t[:34], _why))
                job.result = {"ok": ok_n, "skip": skip_n, "fail": fail_n,
                              "total": len(items),
                              "fails": [{"title": t, "why": w} for t, w in fails]}
                job.set(status="success", progress=100,
                        message="批量完成：成功 %d / 跳过 %d / 失败 %d"
                                % (ok_n, skip_n, fail_n))
            except Stopped:
                job.set(status="stopped", message="已停止")
            except Exception as exc:
                job.set(status="failed", message=str(exc)[:180])
                job.log("批量一键成片失败：%s" % str(exc)[:160])
            finally:
                job.finished_at = time.time()
                try:
                    # ★ 只关本任务窗口（别的分组可能还在跑）
                    await self._close_windows_except(owned=[], log=job.log, note="")
                except Exception:
                    pass

    # ==================================================================
    # 批量发布（按关键词）：每组用关键词搜商品，**逐个**跑一键发布流程
    # ==================================================================
    def start_keyword_batch(self, req: Dict[str, Any],
                            source: str = "manual") -> Dict[str, Any]:
        """
        批量发布：每组「关键词 + 作品个数 +（可选）间隔」，程序自己搜商品、逐个发。

        用户要求（最终版）：
          · 选账号和一键发布的规则一样（一个号只能在一个组里）
          · **组与组之间并行**：两组就开两个窗口各自跑
            （「每组之间是开多个窗口同时运行」）
          · **组内商品串行**：一个商品发布完成才开始下一个
          · 组内商品之间可以设**间隔**（分钟 / 小时，可勾可不勾，可随时停止）
        """
        groups = req.get("groups") or []

        # ★ 商品短标题是**页面级**的：塞进每个组（组里没填就用页面的）
        _page_short = (req.get("cart_short_title") or "").strip()[:10]
        if _page_short:
            for _g in groups:
                if isinstance(_g, dict) and not _g.get("cart_short_title"):
                    _g["cart_short_title"] = _page_short
        if not isinstance(groups, list) or not groups:
            raise ValueError("至少要有一组（发布号 + 百应号 + 豆包号 + 关键词）")
        if len(groups) > 10:
            raise ValueError("一次最多 10 组")

        used = {"publish": set(), "buyin": set(), "doubao": set()}
        clean = []
        for gi, g in enumerate(groups, 1):
            if not isinstance(g, dict):
                raise ValueError("第 %d 组格式不对" % gi)
            pub = (g.get("publish_account_id") or "").strip()
            buy = (g.get("buyin_account_id") or "").strip()
            dou = (g.get("doubao_account_id") or "").strip()
            kw = (g.get("keyword") or "").strip()
            try:
                cnt = int(g.get("count") or 1)
            except Exception:
                cnt = 1
            cnt = max(1, min(3, cnt))
            if not pub or not buy or not dou:
                raise ValueError("第 %d 组要选齐发布号 / 百应号 / 豆包号" % gi)
            if not kw:
                raise ValueError("第 %d 组要填关键词" % gi)
            for role, aid in (("publish", pub), ("buyin", buy), ("doubao", dou)):
                if aid in used[role]:
                    raise ValueError("第 %d 组的%s账号和前面的组重复了"
                                     "（同一个号不能同时出现在两个组里）"
                                     % (gi, {"publish": "发布", "buyin": "百应",
                                             "doubao": "豆包"}[role]))
                used[role].add(aid)
            # 间隔：勾了才生效；分钟或小时
            gap_on = bool(g.get("gap_on"))
            try:
                gap_val = float(g.get("gap_value") or 0)
            except Exception:
                gap_val = 0.0
            unit = (g.get("gap_unit") or "min").strip()
            if unit not in ("min", "hour"):
                unit = "min"
            gap_sec = 0.0
            if gap_on and gap_val > 0:
                gap_sec = gap_val * (3600.0 if unit == "hour" else 60.0)
                gap_sec = min(gap_sec, 12 * 3600.0)      # 最多 12 小时，别设出天际
            clean.append({
                "publish_account_id": pub,
                "buyin_account_id": buy,
                "doubao_account_id": dou,
                "keyword": kw,
                "count": cnt,
                "gap_sec": gap_sec,
                "prompt": (g.get("prompt") or "").strip(),
                "tags": [str(t).strip() for t in (g.get("tags") or [])
                         if str(t).strip()],
                "face_image": (g.get("face_image") or "").strip(),
                "bg_image": (g.get("bg_image") or "").strip(),
                "music": (g.get("music") or "").strip(),
                "music_file": (g.get("music_file") or "").strip(),
                "cart": bool(g.get("cart")),
                # ★ 同样漏了这三个（见 start_pipeline_batch 的说明）
                "cart_short_title": (g.get("cart_short_title") or "").strip()[:10],
                "use_desc": bool(g.get("use_desc")),
                "opt_link": (g.get("opt_link") or "").strip(),
                "opt_target_seconds": float(g.get("opt_target_seconds") or 0),
                "video_seconds": float(g.get("video_seconds") or 0),
                "declare_ai": (g.get("declare_ai") is not False),
                "douyin_web_account_id": (g.get("douyin_web_account_id") or "").strip(),
            })

        # ★ 每组一个独立 job -> 多个窗口同时跑
        jobs_out = []
        # ★ 商品短标题是**页面级**的：groups 填好之后塞进每个组
        _page_short = (req.get("cart_short_title") or "").strip()[:10]
        if _page_short:
            for _g in clean:
                if isinstance(_g, dict) and not _g.get("cart_short_title"):
                    _g["cart_short_title"] = _page_short
        for gi, g in enumerate(clean, 1):
            job = self._new_job(kind="batch",
                                title="批量发布 · 第 %d 组（%s）" % (gi, g["keyword"]))
            gap_txt = ("，商品间隔 %.0f 分钟" % (g["gap_sec"] / 60.0)) if g["gap_sec"] else ""
            job.log("批量发布 第 %d/%d 组：关键词「%s」，%d 个作品%s"
                    % (gi, len(clean), g["keyword"], g["count"], gap_txt))
            job.log("  这一组会自己开一个窗口跑，和其它组**同时进行**")
            self.runner.submit_task(self._run_keyword_batch(job, {"groups": [g],
                                                             "group_no": gi,
                                                             "group_total": len(clean)}), job.id)
            jobs_out.append(job.to_dict())
        return {"ok": True, "jobs": jobs_out,
                "message": "批量发布已开始：%d 组并行运行" % len(jobs_out)}

    async def _run_keyword_batch(self, job: Job, req: Dict[str, Any]) -> None:
        """逐组、逐商品地跑 —— 一个商品发布完才做下一个。"""
        groups = req.get("groups") or []
        job.set(status="running", progress=1)
        ok_total = 0
        fail_total = 0
        try:
            for gi, g in enumerate(groups, 1):
                if job.cancel.is_set():
                    raise Stopped()
                base = (gi - 1) / max(1, len(groups))
                span = 1.0 / max(1, len(groups))
                job.log("")
                job.log("========== 分组 %d/%d：关键词「%s」 =========="
                        % (gi, len(groups), g["keyword"]))

                # ---- ① 用这一组的百应账号搜关键词 ----
                items = await self._batch_search_products(g, job, gi, len(groups))
                if not items:
                    job.log("分组 %d 没搜到商品，跳过" % gi)
                    continue
                job.log("分组 %d 搜到 %d 个商品，开始逐个处理" % (gi, len(items)))

                # ---- ② 逐个商品跑一键发布流程 ----
                for pi, it in enumerate(items, 1):
                    if job.cancel.is_set():
                        raise Stopped()
                    title = (it.get("title") or "")[:30]
                    job.log("")
                    job.log("--- 分组 %d 第 %d/%d 个商品：%s ---"
                            % (gi, pi, len(items), title))
                    # ★ 把「这一个商品」的三样东西绑在一起打出来：
                    #   标题 / 链接 / 图片。用户反馈偶尔出现"购物车链接和商品图
                    #   对不上"—— 打出配对关系，一眼就能看出是不是取错了。
                    _u = (it.get("url") or "").strip()
                    _im = it.get("_pipeline_image") or ""
                    job.log("  商品标题：%s" % (it.get("title") or "")[:50])
                    job.log("  商品链接：%s" % (_u[:100] if _u else "（空）"))
                    job.log("  商品图片：%s" % (os.path.basename(_im) if _im else "（空）"))
                    if not _im:
                        job.log("  ⚠ 这个商品没取到图，不能发（会变成别的图）—— 跳过")
                        fail_total += 1
                        continue
                    if not os.path.isfile(_im):
                        job.log("  ⚠ 商品图文件不存在（%s）—— 跳过" % _im)
                        fail_total += 1
                        continue
                    if not _u:
                        job.log("  ⚠ 这个商品没链接 —— 跳过")
                        fail_total += 1
                        continue
                    job.set(progress=int((base + span * (pi - 1) / max(1, len(items)))
                                         * 100))
                    sub = {
                        "url": (it.get("url") or "").strip(),
                        "product_image": it.get("_pipeline_image") or "",
                        "face_image": g.get("face_image") or "",
                        "bg_image": g.get("bg_image") or "",
                        "prompt": g.get("prompt") or "",
                        "tags": g.get("tags") or [],
                        # _pipeline_core 读的是**复数列表** publish_account_ids，
                        # 只传单数会让 pub_ids 为空 -> 日志「没选发布账号，跳过发布」
                        # -> 视频生成了却不发布（用户反馈）。
                        "publish_account_ids": [g["publish_account_id"]],
                        "publish_account_id": g["publish_account_id"],
                        "buyin_account_id": g["buyin_account_id"],
                        "doubao_account_id": g["doubao_account_id"],
                        "cart": bool(g.get("cart")),
                        "use_desc": bool(g.get("use_desc")),
                        "music": g.get("music") or "",
                        "music_file": g.get("music_file") or "",
                    }
                    if not sub["url"]:
                        job.log("  这个商品没有链接，跳过")
                        fail_total += 1
                        continue
                    try:
                        await self._pipeline_core(job, sub)
                        ok_total += 1
                        job.log("  ✅ 分组 %d 第 %d 个商品完成" % (gi, pi))

                        # ★ 商品之间的间隔（用户要求）：
                        #   第 1 个发布完成后，等设定时间再抓第 2 个。
                        #   等待期间**显示倒计时、可随时停止**（用户选的是 b）。
                        _gap = float(g.get("gap_sec") or 0)
                        if _gap > 0 and pi < len(items):
                            _mins = _gap / 60.0
                            job.log("")
                            job.log("⏳ 按设置等 %.1f 分钟，再抓下一个商品…"
                                    "（想提前开始就点「停止」）" % _mins)
                            _left = _gap
                            _next_note = _gap
                            while _left > 0:
                                if job.cancel.is_set():
                                    raise Stopped()
                                _step = min(5.0, _left)
                                await asyncio.sleep(_step)
                                _left -= _step
                                if _left < _next_note:
                                    _next_note = max(0.0, _left - 300.0)
                                    if _left >= 300:
                                        job.log("  还剩 %.0f 分钟…" % (_left / 60.0))
                                    elif _left > 0:
                                        job.log("  还剩 %.0f 秒…" % _left)
                            job.log("  ⏳ 等够了，开始第 %d 个商品" % (pi + 1))
                    except Stopped:
                        raise
                    except Exception as exc:
                        fail_total += 1
                        job.log("  ⚠ 分组 %d 第 %d 个商品失败（继续下一个）：%s"
                                % (gi, pi, str(exc)[:90]))

            job.set(status="success", progress=100,
                    message="批量发布完成：成功 %d 个，失败 %d 个"
                            % (ok_total, fail_total))
            job.log("")
            job.log("===== 批量发布结束：成功 %d 个，失败 %d 个 ====="
                    % (ok_total, fail_total))
        except Stopped:
            job.set(status="stopped", message="已停止")
            job.log("批量发布已被手动停止")
        except Exception as exc:
            job.set(status="failed", message=str(exc)[:180])
            job.log("批量发布失败：%s" % exc)

    async def _batch_search_products(self, g: Dict[str, Any], job: Job,
                                     gi: int, gn: int):
        """用这一组的百应账号，按关键词搜出前 N 个商品（带链接）。"""
        from core.buyin import BuyinCancelled, BuyinClient, BuyinError, pick_account

        kw = g["keyword"]
        cnt = int(g.get("count") or 1)
        account = pick_account(g["buyin_account_id"])
        job.log("  用百应账号「%s」按「%s」搜 %d 个商品…"
                % (account.get("display_name"), kw, cnt))
        ctx, page = await self.browsers.open_context(account["id"])
        try:
            await self.browsers.warmup(page, config.BUYIN_HOME, job.log)
        except Exception:
            pass
        client = BuyinClient(page, ctx, job.log)
        try:
            await client.ensure_login(cancel=job.cancel, interactive=False)
        except LoginExpired as exc:
            self._handle_login_expired(job, account, exc)
            return []
        items = await client.scrape_picks(kw, limit=cnt, cancel=job.cancel)
        out = []
        for it in (items or []):
            if not (it.get("url") or "").strip():
                continue
            # ★ 把这张商品图落到本地上，并带上路径 ——
            #   否则 _pipeline_core 会"按链接查选品库"，查不到就退回截图，
            #   而截图那一步打开的是 haohuo 链接，会截到扫码登录页（用户反馈）。
            img_path = ""
            try:
                raw = it.get("image")
                if isinstance(raw, (bytes, bytearray)) and raw:
                    nm = "batch_%s_%d_%s.jpg" % (
                        job.id[-6:], len(out), abs(hash(it.get("title") or "")) % 99999)
                    dst = config.UPLOAD_DIR / nm
                    dst.write_bytes(raw)
                    img_path = str(dst)
                    job.log("    商品图已落到本地：%s" % nm)
                else:
                    nm2 = str(it.get("image_file") or it.get("image_url") or "").strip()
                    if nm2:
                        cand = config.UPLOAD_DIR / os.path.basename(nm2)
                        if cand.is_file():
                            img_path = str(cand)
            except Exception as exc:
                job.log("    存商品图出错：%s" % str(exc)[:60])
            it["_pipeline_image"] = img_path
            out.append(it)
            if len(out) >= cnt:
                break
        # 关掉这个页面，别占着浏览器
        try:
            await self.browsers.close_context(account["id"])
        except Exception:
            pass
        return out

    def start_pipeline_batch(self, req: Dict[str, Any],
                             source: str = "manual") -> Dict[str, Any]:
        """
        一键成片**多任务并发**：同一个商品链接，用多组账号同时跑。

        用户要求：「可以通过打开多个窗口来同时进行多项发布任务」。
        每一组 = 发布号 + 百应号 + 豆包号 + 提示词 + 标签；
        链接和"挂不挂购物车"是整个页面共用的。

        这里会**检查账号不许跨组重复** —— 同一个号同时开两个窗口会互相打架，
        所以宁可提前拦住并说清楚，也别等运行到一半两个窗口抢登录态。
        """
        shared_url = (req.get("url") or "").strip()
        shared_music = (req.get("music") or "").strip()
        shared_music_file = (req.get("music_file") or "").strip()
        shared_music_hot = bool(req.get("music_hot"))
        shared_cart = bool(req.get("cart"))   # 页面共用的购物车开关（每组的可以覆盖它）
        raw_tasks = req.get("tasks")
        if raw_tasks is not None and isinstance(raw_tasks, list) and not raw_tasks:
            # 明确传了空数组 —— 这不是"老写法"，是真的没给任务
            raise ValueError("至少要有一组完整的账号（发布号 + 百应号 + 豆包号）")
        if not isinstance(raw_tasks, list) or not raw_tasks:
            # 兼容只传一组的老写法
            raw_tasks = [{
                "publish_account_id": req.get("publish_account_id") or "",
                "buyin_account_id": req.get("buyin_account_id") or "",
                "doubao_account_id": req.get("doubao_account_id") or "",
                "prompt": req.get("prompt") or "",
                "tags": req.get("tags") or [],
            }]
        if len(raw_tasks) > 8:
            raise ValueError("一次最多 8 组（开太多窗口电脑会卡）")

        cart_on = bool(req.get("cart"))
        # ---- 校验 + 查出重 ----
        # seen[账号id] = 在第几组用过
        # ⚠ 只在**跨组**时算冲突 —— 同一个组里，同一个账号可以身兼多职
        #   （比如「土豆炒鸡蛋」既是发布号又是豆包号，它本来就同时有这两个角色）。
        #   之前这里不分青红皂白地报"同一个账号不能用两次"，
        #   结果用户在同一组里选同一个号的两个角色就被拦下了。
        seen: Dict[str, int] = {}
        tasks = []

        # ★ 商品短标题是**页面级**的：塞进每个 task
        label_of = {"publish": "发布号", "buyin": "百应号", "doubao": "豆包号"}
        for i, t in enumerate(raw_tasks, 1):
            if not isinstance(t, dict):
                continue
            # 每一组**各有一个链接和购物车开关**（用户要求）；
            # 没给就退回页面共用的那个（兼容老写法）
            one_url = (t.get("url") or "").strip() or shared_url
            # 音乐也可以每组不同；没给就退回整页共用的那个
            one_face = (t.get("face_image") or "").strip()
            one_bg = (t.get("bg_image") or "").strip()
            one_music = (t.get("music") or "").strip() or shared_music
            one_music_file = (t.get("music_file") or "").strip() or shared_music_file
            one_music_hot = t.get("music_hot")
            one_music_hot = bool(shared_music_hot) if one_music_hot is None \
                else bool(one_music_hot)
            one_cart = t.get("cart")
            one_cart = bool(shared_cart) if one_cart is None else bool(one_cart)
            one = {
                "url": one_url,
                "cart": one_cart,
                "publish_account_id": (t.get("publish_account_id") or "").strip(),
                "buyin_account_id": (t.get("buyin_account_id") or "").strip(),
                "doubao_account_id": (t.get("doubao_account_id") or "").strip(),
                "prompt": (t.get("prompt") or "").strip(),
                "tags": [str(x).strip() for x in (t.get("tags") or []) if str(x).strip()],
                "music": one_music,
                "music_file": one_music_file,
                "music_hot": one_music_hot,
                "face_image": one_face,
                "bg_image": one_bg,
                # ★★★ 这三个以前**漏了** ——
                #   one 是"白名单重建"的字典，没列出来的字段会被静默丢掉，
                #   所以「商品短标题」「作品简介」「通过 FFmpeg 优化」
                #   在一键发布里从来没生效过（用户反馈就是这个）。
                "cart_short_title": (t.get("cart_short_title") or "").strip()[:10],
                "use_desc": bool(t.get("use_desc")),
                "opt_link": (t.get("opt_link") or "").strip(),
                "opt_target_seconds": float(t.get("opt_target_seconds") or 0),
                "video_seconds": float(t.get("video_seconds") or 0),
                # ★ 用户反馈：批量发布没勾「AI 自主声明」也被加上了。
                #   原因：`is not False` 让"没传"也变成 True。改成必须明确 true。
                "declare_ai": bool(t.get("declare_ai")),
                "douyin_web_account_id": (t.get("douyin_web_account_id") or "").strip(),
                # ★ 批量商品清单（选品页批量过来的）—— 别被白名单丢掉
                "items": [dict(x) for x in (t.get("items") or [])
                          if isinstance(x, dict) and (x.get("url") or "").strip()],
                # ★ 批量商品间隔（小时）—— 别被白名单丢掉
                "schedule_hours": float(t.get("schedule_hours") or 0),
            }
            if not one_url and one.get("items"):
                # 只有清单没有单链接：拿清单里第一个当代表链接
                one["url"] = (one["items"][0].get("url") or "").strip()
                one_url = one["url"]
            if not one_url:
                raise ValueError("第 %d 组还没填商品链接" % i)
            if not one_url.lower().startswith(("http://", "https://")):
                raise ValueError("第 %d 组的商品链接要以 http 开头" % i)
            for key, role in (("publish_account_id", "publish"),
                              ("buyin_account_id", "buyin"),
                              ("doubao_account_id", "doubao")):
                aid = one[key]
                if not aid:
                    raise ValueError("第 %d 组还没选%s" % (i, label_of[role]))
                # 只在**别的组**用过才算冲突；同一组内重复用是允许的
                used_in = seen.get(aid)
                if used_in is not None and used_in != i:
                    try:
                        name = store.get_account(aid).get("display_name") or aid
                    except Exception:
                        name = aid
                    raise ValueError(
                        "「%s」被第 %d 组和第 %d 组同时选了 —— "
                        "同一个号开两个窗口会互相抢登录态，请换一个。\n"
                        "（同一组里把一个号同时当发布号和豆包号是可以的）"
                        % (name, used_in, i))
                seen[aid] = i
            tasks.append(one)

        if not tasks:
            raise ValueError("至少要有一组完整的账号")

        jobs = []

        # ★ 商品短标题是**页面级**的：tasks 填好之后塞进每个 task

        _page_short = (req.get("cart_short_title") or "").strip()[:10]

        if _page_short:

            for _t in tasks:

                if isinstance(_t, dict) and not _t.get("cart_short_title"):

                    _t["cart_short_title"] = _page_short
        for one in tasks:
            # ★ 这一组带「商品清单」→ 按批量顺序发（用户要求 2026-10-28）
            _items = one.get("items") or []
            if isinstance(_items, list) and _items:
                try:
                    jobs.append(self.start_picks_batch({
                        "items": _items,
                        # ★ 参考图（脸/背景）必须一起带过去，否则豆包只收到商品图
                        "face_image": (one.get("face_image") or "").strip(),
                        "bg_image": (one.get("bg_image") or "").strip(),
                        "opt_link": (one.get("opt_link") or "").strip(),
                        "use_desc": bool(one.get("use_desc")),
                        "music": one.get("music") or "",
                        "music_file": one.get("music_file") or "",
                        "music_hot": bool(one.get("music_hot")),
                        "publish_account_id": one.get("publish_account_id") or "",
                        "buyin_account_id": one.get("buyin_account_id") or "",
                        "doubao_account_id": one.get("doubao_account_id") or "",
                        "douyin_web_account_id": (one.get("douyin_web_account_id") or "").strip(),
                        "cart": bool(one.get("cart")),
                        "prompt": one.get("prompt") or "",
                        "tags": one.get("tags") or [],
                        "declare_ai": bool(one.get("declare_ai")),
                        "video_seconds": float(one.get("video_seconds") or 0),
                        "opt_target_seconds": float(one.get("opt_target_seconds") or 0),
                        "cart_short_title": (one.get("cart_short_title") or "").strip()[:10],
                        # ★ 批量商品间隔（小时，最少 1）
                        "schedule_hours": float(one.get("schedule_hours") or 0),
                    }, source=source))
                except Exception as exc:
                    jobs.append({"id": "", "error": str(exc)})
                continue
            try:
                jobs.append(self.start_pipeline({
                    "url": one["url"], "cart": one["cart"],
                    "publish_account_id": one["publish_account_id"],
                    "buyin_account_id": one["buyin_account_id"],
                    "doubao_account_id": one["doubao_account_id"],
                    "prompt": one["prompt"], "tags": one["tags"],
                    "music": one["music"], "music_file": one["music_file"],
                    "music_hot": one["music_hot"],
                    "face_image": one["face_image"],
                    "bg_image": one["bg_image"],
                    "use_desc": bool(one.get("use_desc")),
                    # ★ 勾了「通过 FFmpeg 优化」就带上抖音音频链接
                    "opt_link": (one.get("opt_link") or "").strip(),
                    "opt_target_seconds": float(one.get("opt_target_seconds") or 0),
                    "video_seconds": float(one.get("video_seconds") or 0),
                    "declare_ai": bool(one.get("declare_ai")),
                    "douyin_web_account_id": (one.get("douyin_web_account_id") or "").strip(),
                    # ★ 商品短标题（页面级已塞进每个 task）
                    "cart_short_title": (one.get("cart_short_title") or "").strip()[:10],
                }, source=source))
            except Exception as exc:
                # 有一组提交失败不影响别的，把失败原因记下来
                jobs.append({"id": "", "error": str(exc)})
        return {"jobs": jobs, "count": len(tasks),
                "urls": [t["url"] for t in tasks]}

    def start_pipeline(self, req: Dict[str, Any], source: str = "manual") -> Dict[str, Any]:
        """
        给一个商品链接，用**指定的**百应/豆包/发布账号走完：
        截图 → 生成视频 → 发布作品（可挂购物车）。
        """
        url = (req.get("url") or "").strip()
        if not url:
            raise ValueError("请先粘贴商品链接")
        if not (req.get("publish_account_id") or "").strip():
            raise ValueError("请先选发布账号")
        if not (req.get("buyin_account_id") or "").strip():
            raise ValueError("请先选百应账号（用它按链接截图）")
        if not (req.get("doubao_account_id") or "").strip():
            raise ValueError("请先选豆包账号（用它生成视频）")

        job = self._new_job(kind="pipeline", nickname="一键成片")
        job.source = source
        job.set(status="pending", progress=0, message="等待开始")
        job.log("商品链接：%s" % url)
        job.log("购物车：%s" % ("要挂" if req.get("cart") else "不挂"))
        # 三个账号：界面/接口传的是**单数**（publish_account_id），
        # 而公共链路 _pipeline_core 读的是**复数列表**（publish_account_ids）——
        # 之前这里原样透传，导致"选了发布账号却说没选、直接跳过发布"。
        # 统一在这里转一次，别让两边各记各的名字。
        r2 = dict(req or {})
        pub = (r2.get("publish_account_id") or "").strip()
        pubs = [x for x in (r2.get("publish_account_ids") or []) if x]
        if pub and pub not in pubs:
            pubs = [pub]          # 一键成片页只选一个发布号
        r2["publish_account_ids"] = pubs
        job.log("用这个发布号：%s" % (pub or "（没选）"))
        self.runner.submit_task(self._run_pipeline(job, r2), job.id)
        return job.to_dict()

    async def _run_pipeline(self, job: Job, req: Dict[str, Any]) -> None:
        await self._pipeline_core(job, req)

    async def _run_oneclick(self, job: Job, item: Dict[str, Any],
                            req: Dict[str, Any]) -> None:
        """
        选品页的「一键运行」—— 把选品结果转成通用链路要的参数，然后走同一条路。
        """
        job.log("商品：%s" % item.get("title"))
        job.log("链接：%s" % item.get("url"))
        buyin_acc = (req.get("buyin_account_id") or "").strip()
        if not buyin_acc:
            try:
                from core.buyin import pick_account as _pk

                buyin_acc = _pk("")["id"]
            except Exception:
                buyin_acc = ""
        doubao_acc = (req.get("doubao_account_id") or "").strip()
        if not doubao_acc:
            try:
                for a in store.list_accounts():
                    if config.ROLE_DOUBAO in (a.get("roles") or []):
                        doubao_acc = a["id"]
                        break
            except Exception:
                pass
        pub_ids = [x for x in (req.get("publish_account_ids") or []) if x]
        if not pub_ids:
            try:
                for a in store.list_accounts():
                    if config.ROLE_PUBLISH in (a.get("roles") or []):
                        pub_ids = [a["id"]]
                        break
            except Exception:
                pass
        setinfo = item.get("_set") or {}
        await self._pipeline_core(job, {
            "url": item.get("url") or "",
            "cart": bool(req.get("cart", True)),      # 选品一键运行默认挂购物车
            "only_shot": bool(req.get("only_shot")),
            "prompt": req.get("doubao_prompt") or req.get("prompt") or "",
            "buyin_account_id": buyin_acc,
            "doubao_account_id": doubao_acc,
            "publish_account_ids": pub_ids,
            "title": item.get("title") or "",
            "caption": item.get("title") or "",
            "tags": [],
            "fallback_title": setinfo.get("prompt") or "",
        })

    def start_product(self, req: Dict[str, Any], source: str = "manual") -> Dict[str, Any]:
        label = "页面探测" if req.get("probe") else (req.get("keyword") or req.get("url") or "选品")
        job = self._new_job(kind="product", nickname=label[:18])
        job.source = source
        job.title = label[:80]
        job.set(status="pending", progress=0, message="等待开始")
        job.log("已提交选品任务：%s" % label)
        self.runner.submit_task(self._run_product(job, req), job.id)
        return job.to_dict()

    def _handle_login_expired(self, job: Job, account: Dict[str, Any], exc) -> str:
        """
        操作类任务遇到登录过期：**标记账号 + 明确提醒 + 停止任务**。

        返回给用户看的文案。
        """
        from core import store

        name = (account or {}).get("display_name") or (account or {}).get("nickname") or "这个账号"
        service = getattr(exc, "service", "") or ""
        label = {"publish": "抖音创作者中心（发布号）", "buyin": "百应",
                 "doubao": "豆包"}.get(service, "相关服务")
        try:
            store.mark_login_expired(account, "%s 登录态失效" % label)
        except Exception:
            pass

        job.log("🔒 「%s」的%s登录态已过期，需要重新登录 —— **本次任务已立即停止**（没有干等扫码）"
                % (name, label))
        job.log("   重新登录：在账号卡片上点对应角色的「登录」按钮，或者对智能体说"
                "「重新登录 %s」" % name)
        notice = "%s 的%s登录态已过期，需要重新登录。" % (name, label)
        job.set(status="failed", message=notice)
        return notice

    @staticmethod
    def _login_expired_names() -> str:
        """把当前所有需要重新登录的账号拼成一句话，方便直接念给用户。"""
        from core import store

        need = store.list_need_login()
        if not need:
            return ""
        return "、".join((a.get("display_name") or a.get("nickname") or a.get("id"))
                        for a in need)


    async def _run_product(self, job: Job, req: Dict[str, Any]) -> None:
        async with self._browser_slot(job):
            from core.buyin import BuyinCancelled, BuyinClient, BuyinError, pick_account

            job.set(status="running", progress=3)
            try:
                account = pick_account((req.get("account_id") or "").strip())
                job.log("用这个账号的登录态：%s" % account.get("display_name"))
                ctx, page = await self.browsers.open_context(account["id"])
                # 预热：自动化用的是一套全新资料（没缓存），第一次打开百应要现下
                # 大量 JS/接口，紧接着搜索很容易超时。先加载一轮再干活。
                try:
                    await self.browsers.warmup(page, config.BUYIN_HOME, job.log)
                except Exception as _we:
                    job.log("预热跳过：%s" % _we)
                client = BuyinClient(page, ctx, job.log)
                try:
                    await client.ensure_login(cancel=job.cancel, interactive=False)
                except LoginExpired as exc:
                    self._handle_login_expired(job, account, exc)
                    return
                job.set(progress=25)

                product: Optional[Dict[str, Any]] = None
                if req.get("probe"):
                    job.log("开始探测百应页面结构（用来修选择器）…")
                    try:
                        await client.goto_picking_hall()
                    except Exception:
                        pass
                    info = await client.probe()
                    await self._shoot(client.page, job)
                    job.log("页面地址：%s" % info.get("url", ""))
                    job.log("页面标题：%s" % info.get("title", ""))
                    for key, label in (("buttons", "按钮"), ("inputs", "输入框"), ("links", "链接")):
                        job.log("—— 可见%s ——" % label)
                        for it in (info.get(key) or [])[:25]:
                            job.log("   [%s] %s" % (it.get("href") or it.get("cls", ""), it.get("text", "")))
                    job.result = {"probe": info, "source": "buyin"}
                    job.set(status="success", progress=100, message="页面结构已导出，看下面的日志")
                    return

                if req.get("url"):
                    want = str(req["url"]).strip()
                    # 按要求：先把链接填进选品广场的搜索框 → 出现该商品 → 点它进商品页
                    job.set(progress=35)
                    # 用户要求：在顶部输入链接**直接跳转**商品页，不要先去搜索框搜。
                    # 搜索框那条路是选品页的逻辑（搜关键词再看下面列表），
                    # 用它处理商品链接会多绕一步、还容易点到别的商品。
                    job.log('直接用链接跳转到商品页：%s' % want[:80])
                    await client.open_product(want, cancel=job.cancel)
                    # 用户要求：商品页要**停留一会儿**再取信息 —— 图和按钮不是立刻就有，
                    # 只停一秒会取不到图、也复制不到链接。
                    _dwell = float(getattr(config, "BUYIN_PRODUCT_DWELL", 10.0))
                    if _dwell > 1:
                        job.log("  在商品页停留 %.0f 秒等它加载完…" % _dwell)
                        _w = 0.0
                        while _w < _dwell:
                            if job.cancel.is_set():
                                raise RuntimeError("已停止")
                            await asyncio.sleep(1.0)
                            _w += 1.0
                    product = await client.extract_product(fallback_url=want)
                    product['search_query'] = ''
                    product['direct'] = True
                else:
                    keyword = str(req.get("keyword") or "")
                    top = int(req.get("top") or config.BUYIN_DEFAULT_TOP)
                    await client.log("按关键词搜索商品：%s" % keyword)
                    items = await client.search(
                        keyword,
                        limit=int(req.get("limit") or 12),
                        cancel=job.cancel,
                        min_commission=float(req.get("min_commission") or 0),
                        min_sales=float(req.get("min_sales") or 0),
                        min_price=float(req.get("min_price") or 0),
                        max_price=float(req.get("max_price") or 0),
                    )
                    if not items:
                        raise BuyinError(
                            "没搜到商品。换个关键词试试，或者直接把商品链接给我（按链接方式更稳）。"
                        )
                    # 按销量取前 N（用户要求：根据销量排行选最火的几个）
                    if top > 0:
                        from core import links as links_mod

                        items = items[:top]
                        job.log("按销量取前 %d 个商品" % len(items))
                        got = []
                        for idx, it in enumerate(items, 1):
                            if job.cancel.is_set():
                                raise Stopped()
                            job.set(progress=40 + int(idx / max(1, len(items)) * 45),
                                    message="处理第 %d/%d 个商品…" % (idx, len(items)))
                            url = it.get("url") or ""
                            title = it.get("title") or ""
                            if not url:
                                continue
                            try:
                                await client.open_product(url, cancel=job.cancel)
                                one = await client.extract_product(fallback_url=url)
                            except Exception as exc:
                                job.log("  第 %d 个打不开，跳过：%s" % (idx, exc))
                                continue
                            one["title"] = one.get("title") or title
                            one["keyword"] = keyword
                            files = []
                            if req.get("download", True):
                                try:
                                    files = await client.download_images(
                                        one, limit=int(req.get("images_per_product")
                                                       or req.get("image_limit") or 1),
                                        cancel=job.cancel
                                    )
                                except Exception as exc:
                                    job.log("  第 %d 个的图没下下来：%s" % (idx, exc))
                            one["files"] = files
                            one["downloaded"] = len(files)
                            got.append(one)
                            # ★ 抓完图就退回百应列表页 ——
                            # 否则商品预览页（haohuo.jinritemai.com）会一直开着，
                            # 跑 5 个商品就挂 5 个窗口（用户反馈过"每次都没关闭"）。
                            try:
                                await client.back_to_hall()
                            except Exception as exc:
                                job.log("  退回列表页失败（不影响结果）：%s" % exc)
                            # 点商品可能开了新标签，顺手清掉，别越挂越多
                            try:
                                await client._close_extra_pages(quiet=True)
                            except Exception:
                                pass
                            # 链接单独进链接库（可以复制）
                            try:
                                links_mod.add_link(
                                    one.get("url") or url,
                                    title=one.get("title") or title,
                                    price=one.get("price") or "",
                                    keyword=keyword,
                                    sales=it.get("sales") or "",
                                    image=(files[0].get("name") if files else ""),
                                    image_url=(files[0].get("source_url") if files else ""),
                                )
                                job.log("  第 %d 个：%s -> 链接已存入链接库"
                                        % (idx, (one.get("title") or title or "")[:24]))
                            except Exception as exc:
                                job.log("  第 %d 个链接入库失败：%s" % (idx, exc))

                        product = {
                            "title": "%s（销量前 %d 名）" % (keyword, len(got)),
                            "keyword": keyword,
                            "items": got,
                            "count": len(got),
                            "files": [f for one in got for f in (one.get("files") or [])],
                            "url": got[0].get("url") if got else "",
                            "images": [u for one in got for u in (one.get("images") or [])][:12],
                            "source": "buyin",
                            "downloaded": sum(one.get("downloaded", 0) for one in got),
                        }
                        # ★ 选品报表（商品 + 佣金 + 图 + 链接）
                        try:
                            from core import report as report_mod

                            rep = report_mod.product_report(keyword, got)
                            product["report"] = rep
                            job.log("选品报表已生成：%s" % (rep.get("csv") or ""))
                            s = rep.get("summary") or {}
                            job.log("  共 %s 个商品，平均佣金率 %s%%，平均到手价 ¥%s"
                                    % (s.get("商品数"), s.get("平均佣金率%"), s.get("平均到手价")))
                            if s.get("最高佣金"):
                                job.log("  佣金最高：%s（%s%%）"
                                        % (s.get("最高佣金"), s.get("最高佣金率%")))
                            if s.get("最热销"):
                                job.log("  最热销：%s（%s）" % (s.get("最热销"), s.get("最热销月销")))
                        except Exception as exc:
                            job.log("报表生成失败（不影响选品）：%s" % exc)

                        job.set(progress=95)
                        job.result = product
                        job.set(
                            status="success",
                            progress=100,
                            message="已取销量前 %d 个商品，图片 %d 张入库，链接已存链接库"
                                    % (len(got), product["downloaded"]),
                        )
                        return

                    pick = next((i for i in items if i.get("url")), items[0])
                    job.log("选中：%s" % (pick.get("title") or pick.get("url") or "第一个"))
                    if pick.get("url"):
                        await client.open_product(str(pick["url"]), cancel=job.cancel)
                    product = await client.extract_product(fallback_url=str(pick.get("url") or ""))
                    if not product.get("title"):
                        product["title"] = pick.get("title", "")
                    product["keyword"] = keyword
                    product["candidates"] = items[:8]

                job.set(progress=60)
                if req.get("download", True):
                    files = await client.download_images(
                        product, limit=int(req.get("image_limit") or 5), cancel=job.cancel
                    )
                    product["files"] = files
                    product["downloaded"] = len(files)
                # 抓完把百应页面都关掉（用户要求：截取后关闭所有百应页面）
                try:
                    await client.close_all_buyin_pages()
                except Exception:
                    pass

                job.set(progress=95)
                job.result = product
                title = (product.get("title") or "").strip() or "（没抓到标题）"
                job.set(
                    status="success",
                    progress=100,
                    message="已提取商品：%s（%d 张图）" % (title[:30], product.get("downloaded", 0)),
                )
                if product.get("url"):
                    job.log("商品链接：%s" % product["url"])
                # 截取完成后，把过程中多开出来的商品页关掉（用户要求）
                try:
                    keep = set()
                    for p in ctx.pages:
                        if p is page or p.url.startswith("http") and "jinritemai" not in p.url:
                            keep.add(p)
                    closed = 0
                    for p in list(ctx.pages):
                        if p in keep:
                            continue
                        try:
                            await p.close()
                            closed += 1
                        except Exception:
                            continue
                    if closed:
                        job.log("已关闭 %d 个多出来的商品页窗口" % closed)
                except Exception:
                    pass
            except (BuyinCancelled, Stopped):
                job.set(status="stopped", message="已被手动停止")
                job.log("选品任务已停止")
            except BuyinError as exc:
                job.set(status="failed", message=str(exc))
                job.log("选品失败：%s" % exc)
            except Exception as exc:
                job.set(status="failed", message="未预期的错误：%s" % exc)
                job.log("选品出错：%r" % exc)
            finally:
                job.finished_at = time.time()
                # ★ 任务结束必须把浏览器窗口关掉，
                #   否则商品预览页会一直挂在桌面上（用户反馈过"每次都没关闭"）。
                if getattr(config, "KEEP_BROWSER_OPEN", False):
                    job.log("（设置里开了「保留浏览器窗口」，本次不自动关闭）")
                else:
                    # 先把百应页面逐个关掉，再关整个 context —— 双保险
                    try:
                        await client.close_all_buyin_pages()
                    except Exception:
                        pass
                    try:
                        # ⚠ 这里以前写的是 account_id —— 那个变量在 _run_product 里
                        #   根本不存在（用的是 account["id"]），所以每次都会抛
                        #   NameError 被 except 吞掉，日志显示"关窗口失败"，
                        #   实际上窗口根本没关。
                        await self.browsers.close_context(
                            account["id"] if isinstance(account, dict) else str(account))
                        job.log("已关闭本次选品用的浏览器窗口")
                    except Exception as exc:
                        job.log("关窗口失败（可以手动关）：%s" % exc)

    # ------------------------------------------------------------------
    def shutdown(self, force: bool = False) -> None:
        """
        停掉所有任务。

        force=True（强制停止）时，除了置取消标志，还会把**没跑起来或已经卡死**的
        任务直接标成"已停止"并从运行列表里摘掉 —— 否则用户会看到
        "点了强制停止但任务还在那儿挂着"（用户反馈过这种情况：
        任务其实在建协程时就报错了，根本没在执行，所以取消标志永远没人检查）。
        """
        import time as _t

        for job in self.running_jobs():
            job.cancel.set()
            if not force:
                continue
            # 强制模式：直接判死，别让界面一直显示"运行中"
            try:
                if job.status not in ("success", "failed", "stopped"):
                    job.set(status="stopped", message="已被强制停止",
                            finished_at=_t.time())
                    job.log("已被强制停止（不再等待它自己退出）")
            except Exception:
                pass
        if force:
            # 保险：把内部列表里所有没结束的都清掉
            try:
                for jid, job in list(getattr(self, "_jobs", {}).items()):
                    if getattr(job, "status", "") not in ("success", "failed", "stopped"):
                        job.set(status="stopped", message="已被强制停止")
            except Exception:
                pass

    def start_qc_big_add(self, big_account_id: str, douyin_id: str,
                         coop_code: str) -> Dict[str, Any]:
        """大千川号：添加一个小千川号（抖音号授权）。"""
        job = self._new_job(kind="qc_big_add", nickname="大千川·添加小千川号")
        job.set(status="running", progress=5)
        self.runner.submit_task(self._run_qc_big_add(job, big_account_id,
                                               douyin_id, coop_code), job.id)
        return job.to_dict()

    async def _run_qc_big_add(self, job: "Job", big_account_id: str,
                              douyin_id: str, coop_code: str) -> None:
        from core import qc_big

        try:
            job.log("【大千川】给小千川号做抖音号授权：%s" % douyin_id)
            res = await qc_big.add_small(self.browsers, big_account_id,
                                         douyin_id, coop_code, job.log)
            if res.get("ok"):
                item = {"nickname": res.get("nickname") or douyin_id,
                        "douyin_id": douyin_id,
                        "avatar": res.get("avatar") or "",
                        "status": "授权生效",
                        "added_at": time.strftime("%Y-%m-%d %H:%M:%S")}
                qc_big.add_small_record(big_account_id, item)
                job.set(status="success", progress=100,
                        message=res.get("message") or "已添加")
                job.log("✅ 已添加小千川号：%s" % item["nickname"])
            else:
                job.set(status="failed", progress=100,
                        message=res.get("message") or "添加失败")
                job.log("❌ %s" % (res.get("message") or "添加失败"))
        except Exception as exc:
            job.set(status="failed", message="出错：%s" % str(exc)[:80])
            job.log("❌ 出错：%s" % str(exc)[:120])
        finally:
            job.finished_at = time.time()

    # ------------------------------------------------------------------
    # 看门狗：检测"卡住不动"的任务
    # ------------------------------------------------------------------
    def start_watchdog(self) -> None:
        if getattr(self, "_wd_started", False):
            return
        self._wd_started = True
        t = threading.Thread(target=self._watchdog_loop, daemon=True)
        t.start()

    def _watchdog_loop(self) -> None:
        import time as _t

        while True:
            try:
                _t.sleep(20)
                now = _t.time()
                for job in self.running_jobs():
                    if getattr(job, "status", "") not in ("running", "pending"):
                        continue
                    last = float(getattr(job, "last_ts", now) or now)
                    idle = now - last
                    acc = str(getattr(job, "account_id", "") or "")
                    warned = int(getattr(job, "wd_warned", 0) or 0)
                    if idle > 240 and warned < 1:
                        job.wd_warned = 1
                        job.log("⏱ 已 %.0f 秒没有进展，可能在页面上卡住了 ——"
                                "自动刷新页面重试一次" % idle)
                        if acc:
                            # ★ 2026-11-04：reload 可能本身也卡住，加超时 + 只对已停任务忽略
                            try:
                                async def _safe_reload(_acc=acc):
                                    try:
                                        await asyncio.wait_for(
                                            self.browsers.reload_account(_acc), timeout=45)
                                    except Exception:
                                        pass
                                self.runner.submit(_safe_reload())
                            except Exception:
                                pass
                    elif idle > 480 and warned < 2:
                        job.wd_warned = 2
                        job.log("⛔ 卡了 %.0f 秒还没进展 —— 先判这个任务失败，"
                                "请再点一次「再投一次」" % idle)
                        try:
                            job.set(status="failed",
                                    message="卡住超时（已自动刷新但仍无进展）")
                        except Exception:
                            pass
            except Exception:
                pass

    def force_stop_all(self) -> Dict[str, Any]:
        """强制停止：置取消标志 + 清理卡死任务 + 关浏览器 + 杀残留。"""
        from core.browser import kill_leftover_browsers

        detail: Dict[str, Any] = {"jobs": 0, "killed": 0, "errors": []}
        try:
            detail["jobs"] = len(self.running_jobs())
            # ★ 先把所有协程任务 cancel 掉，再走 shutdown（否则页面 await 会一直卡）
            try:
                detail["cancelled"] = self.runner.cancel_all()
            except Exception as exc:
                detail["errors"].append("取消协程：%s" % exc)
            self.shutdown(force=True)
        except Exception as exc:
            detail["errors"].append("停任务：%s" % exc)
        try:
            # ★ 先上"禁止开新窗口"的闸，再杀残留 —— 否则杀了又弹出来。
            #   重新开始任务时会解闸（见 start_pipeline / start 系列）。
            self.browsers.block_new_windows(True)
            detail["errors"].append("已锁定：停止期间不会再弹新窗口")
        except Exception as exc:
            detail["errors"].append("上闸失败：%s" % exc)
        try:
            # ★ 只杀**当前没有任务在用**的账号浏览器，避免把别的分组
            #   正在发布作品的窗口一起杀掉（用户反馈）。
            _busy = []
            try:
                for _j in self.running_jobs():
                    for _a in (getattr(_j, "account_ids", None) or []):
                        _busy.append(_a)
            except Exception:
                pass
            detail["killed"] = kill_leftover_browsers(keep_accounts=_busy)
        except Exception as exc:
            detail["errors"].append("清残留：%s" % exc)
        try:
            # ★ 关键：把账号锁 / 使用计数 / 上下文表全部清空，
            #   否则下次任务会一直等一把"死任务"占着的锁（启动不了）。
            _n = self.browsers.force_reset_all()
            detail["errors"].append("已重置 %d 个账号锁" % _n)
        except Exception as exc:
            detail["errors"].append("重置账号锁失败：%s" % exc)
        return detail
