# -*- coding: utf-8 -*-
"""
豆包账号的「今日生成视频次数」。

用户要求：
  · 一个豆包号**一天最多生成 5 次**视频，用完了要明确提示；
  · 控制台的账号那里要能看到已经生成了几次。

为什么单独一个文件：次数要**按天重置**、要能跨任务读，逻辑集中一处不容易错。
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Dict

import config
from core import jsonstore


def _today() -> str:
    return _dt.date.today().isoformat()


def _path():
    return config.DATA_DIR / config.DOUBAO_QUOTA_FILE


def _load() -> Dict[str, Any]:
    try:
        doc = jsonstore.read_json(_path(), default={}) or {}
    except Exception:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    # 不是今天的就丢掉（按天重置）
    if doc.get("date") != _today():
        return {"date": _today(), "counts": {}}
    if not isinstance(doc.get("counts"), dict):
        doc["counts"] = {}
    return doc


def _save(doc: Dict[str, Any]) -> None:
    try:
        jsonstore.write_json(_path(), doc)
    except Exception:
        pass


def used(account_id: str) -> int:
    """这个号今天已经生成了几次。"""
    if not account_id:
        return 0
    return int((_load().get("counts") or {}).get(str(account_id), 0) or 0)


def limit() -> int:
    return max(1, int(getattr(config, "DOUBAO_DAILY_LIMIT", 5)))


def left(account_id: str) -> int:
    return max(0, limit() - used(account_id))


def is_full(account_id: str) -> bool:
    return used(account_id) >= limit()


def add(account_id: str, n: int = 1) -> int:
    """记一次（生成成功后调）。返回今天的总数。"""
    if not account_id:
        return 0
    doc = _load()
    cur = int(doc["counts"].get(str(account_id), 0) or 0) + int(n)
    doc["counts"][str(account_id)] = cur
    _save(doc)
    return cur


def mark_full(account_id: str) -> int:
    """
    **把某个豆包号今天的额度直接记满。**

    为什么需要这个：豆包有时候不是"次数用完"（我们本地计数还没满），
    而是它自己回了「今日视频生成免费次数用完了」——
    这时必须立刻停掉任务，并把本地计数记满，
    不然程序还会一直用这个号去试，白等一轮又一轮。
    """
    if not account_id:
        return 0
    try:
        doc = _load()
        counts = doc.get("counts") or {}
        lim = limit()
        cur = int(counts.get(account_id) or 0)
        if cur < lim:
            counts[account_id] = lim
            doc["counts"] = counts
            _save(doc)
        return lim
    except Exception:
        return 0


def reset(account_id: str = "") -> None:
    """清零（用户手动重置某号或全部）。"""
    doc = _load()
    if account_id:
        doc["counts"].pop(str(account_id), None)
    else:
        doc["counts"] = {}
    _save(doc)


def info(account_id: str) -> Dict[str, Any]:
    """
    给界面/接口用的一份说明。

    返回 {count, limit, left, text, full}
    """
    u = used(account_id)
    l = limit()
    return {
        "count": u,
        "limit": l,
        "left": max(0, l - u),
        "text": "今日 %d/%d" % (u, l),
        "full": u >= l,
    }


def decorate(account: Dict[str, Any]) -> Dict[str, Any]:
    """
    给账号字典挂上额度字段（控制台要用）。

    只在**豆包号**上挂；别的角色不挂，免得界面显示 0/0。
    """
    try:
        roles = account.get("roles") or []
        is_doubao = ("doubao" in roles) or (account.get("role") == "doubao")
        if not is_doubao:
            return account
        i = info(account.get("id") or "")
        account["doubao_video_count"] = i["count"]
        account["doubao_video_limit"] = i["limit"]
        account["doubao_video_left"] = i["left"]
        account["doubao_quota_text"] = i["text"]
        account["doubao_quota_full"] = i["full"]
    except Exception:
        pass
    return account
