# -*- coding: utf-8 -*-
"""小千川投放助手 —— 账号动作（登录/检测/删除），给 app.py 调。"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, Tuple

from . import bootstrap

bootstrap.init()

import config                                     # noqa: E402
from core import store                            # noqa: E402
from core.qianchuan import QianchuanClient        # noqa: E402
from core.runner import RUNNER                    # noqa: E402
from . import worker                              # noqa: E402


def login_new_account(timeout: int = 300) -> None:
    """新建一个千川号槽位 → 打开登录页 → 等扫码 → 存昵称头像。"""

    async def _do() -> None:
        acc = store.add_account(nickname="", status="logging_in",
                                note="千川号", roles=["qianchuan"])
        aid = acc["id"]
        bm = worker.browsers()
        ctx = None
        try:
            ctx, page = await bm.open_context(aid)
            cli = QianchuanClient(page, ctx, lambda m: None, account_id=aid)
            await cli.ensure_login(interactive=True)
            if not await cli.is_logged_in():
                store.update_account(aid, status="need_login",
                                     status_text="未完成登录")
                return
            info = {}
            try:
                info = await cli.capture_profile()
            except Exception:
                info = {}
            name = (info.get("nickname") or info.get("display_name")
                    or "千川号")
            upd: Dict[str, Any] = {"status": "logged_in",
                                   "status_text": "已登录",
                                   "display_name": name}
            if info.get("advertiser_id"):
                upd["advertiser_id"] = info["advertiser_id"]
            if info.get("avatar_path"):
                upd["avatar"] = info["avatar_path"]
            store.update_account(aid, **upd)
        finally:
            try:
                await bm.close_context(aid, force=True)
            except Exception:
                pass

    RUNNER.run(_do(), timeout=timeout + 120)


def check_account(aid: str) -> Tuple[bool, str]:
    """检测登录态（不开扫码，只看已登录没有）。"""

    async def _do() -> Tuple[bool, str]:
        bm = worker.browsers()
        try:
            ctx, page = await bm.open_context(aid)
            cli = QianchuanClient(page, ctx, lambda m: None, account_id=aid)
            ok = await cli.is_logged_in()
            if ok:
                info = {}
                try:
                    info = await cli.capture_profile()
                except Exception:
                    info = {}
                name = info.get("nickname") or info.get("display_name") or ""
                upd: Dict[str, Any] = {"status": "logged_in", "status_text": "已登录"}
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

    return RUNNER.run(_do(), timeout=180)


def delete_account(aid: str) -> None:
    """删掉账号（连带它的浏览器 profile 目录）。"""
    try:
        store.delete_account(aid)
    except Exception:
        # 兼容不同版本的 store 命名
        if hasattr(store, "remove_account"):
            store.remove_account(aid)
        else:
            raise
