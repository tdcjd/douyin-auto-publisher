# -*- coding: utf-8 -*-
"""
后台事件循环线程。

Flask 是同步的，Playwright 是异步的；如果直接在请求线程里
asyncio.run()，浏览器就没法在多个请求之间复用。
所以这里单独起一条线程跑一个常驻事件循环，所有浏览器操作都提交给它。
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from typing import Any, Coroutine


class AsyncLoopThread:
    """常驻事件循环线程。"""

    def __init__(self, name: str = "douyin-async-loop") -> None:
        self._lock = threading.Lock()
        self._tasks: dict = {}          # id(task) -> (key, task)
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        return self._loop

    def submit(self, coro: Coroutine) -> concurrent.futures.Future:
        """把协程丢进后台循环，立刻返回 Future（不阻塞 Flask 请求线程）。"""
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    # ------------------------------------------------------------------
    # ★ 2026-11-04：让"停止"真的能停 —— 记住每个任务，支持按 key 取消
    # ------------------------------------------------------------------
    def submit_task(self, coro: Coroutine, key: str = "") -> concurrent.futures.Future:
        """
        提交一个"可取消"的任务（长任务都用这个）。

        key 一般是 job.id；停止时用 cancel_key(key) 调 asyncio.Task.cancel()，
        会立刻在 await 处抛 CancelledError —— 比"置取消标志等它自己发现"可靠。

        ★ 登记必须发生在**协程内部**：用 call_soon_threadsafe 去登记时
          asyncio.current_task() 是 None，登记不上 → cancel 打不到目标（旧 bug）。
        """
        async def _register_and_run():
            try:
                task = asyncio.current_task()
            except Exception:
                task = None
            if task is not None:
                with self._lock:
                    self._tasks[id(task)] = (key, task)
                task.add_done_callback(lambda _t: self._forget(id(_t)))
            return await coro

        return asyncio.run_coroutine_threadsafe(_register_and_run(), self._loop)

    def _forget(self, tid: int) -> None:
        with self._lock:
            self._tasks.pop(tid, None)

    def cancel_key(self, key: str) -> int:
        """取消某个 key 对应的所有任务；返回取消数量。"""
        n = 0
        with self._lock:
            items = [(tid, t) for tid, (k, t) in self._tasks.items()
                     if k and k == key]
        for tid, task in items:
            try:
                self._loop.call_soon_threadsafe(task.cancel)
                n += 1
            except Exception:
                pass
        return n

    def cancel_all(self) -> int:
        """取消所有登记在册的长任务。"""
        n = 0
        with self._lock:
            items = [(tid, t) for tid, (_k, t) in self._tasks.items()]
        for tid, task in items:
            try:
                self._loop.call_soon_threadsafe(task.cancel)
                n += 1
            except Exception:
                pass
        return n

    def active_tasks(self) -> int:
        with self._lock:
            return len(self._tasks)

    def run(self, coro: Coroutine, timeout: float | None = None) -> Any:
        """提交并等待结果（只在确实需要同步返回时使用）。"""
        return self.submit(coro).result(timeout)

    def call_soon(self, fn, *args) -> None:
        self._loop.call_soon_threadsafe(fn, *args)

    def stop(self) -> None:
        try:
            self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass


# 全局唯一的后台循环
RUNNER = AsyncLoopThread()
