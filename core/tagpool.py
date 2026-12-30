# -*- coding: utf-8 -*-
"""
标签库 —— 一键成片里「🎲 随机选 5 个」用的素材。

为什么单独做一个：
  之前随机标签是**只**从素材库里读的，而素材库的标签只能靠"给某个素材打标签"产生 ——
  用户根本找不到地方加（问过"标签的随机素材在哪里添加？"）。
  所以给一个**独立、能直接增删**的标签池，界面上点「管理标签库」就能改。

标签来源按优先级合并：
  ① 这个标签池（用户在界面上加的）
  ② 素材库里已经用过的标签（打素材时顺手加的）
"""
from __future__ import annotations

from typing import Any, Dict, List

import config
from core import jsonstore

POOL_FILE = config.DATA_DIR / "tag_pool.json"

# 首次使用时给一批通用的，别让用户面对空列表
DEFAULT_TAGS = [
    "好物推荐", "种草", "日常分享", "必买", "推荐",
    "穿搭", "变美", "性价比", "开箱", "实测",
]

MAX_TAGS = 200


def _load() -> List[str]:
    if not POOL_FILE.is_file():
        return list(DEFAULT_TAGS)
    try:
        doc = jsonstore.read_json(POOL_FILE)
    except Exception:
        return list(DEFAULT_TAGS)
    if isinstance(doc, dict):
        tags = doc.get("tags")
    elif isinstance(doc, list):
        tags = doc
    else:
        tags = None
    if not isinstance(tags, list):
        return list(DEFAULT_TAGS)
    out = []
    for t in tags:
        t = str(t).strip()
        if t and t not in out:
            out.append(t)
    return out[:MAX_TAGS]


def _save(tags: List[str]) -> List[str]:
    out: List[str] = []
    for t in tags:
        t = str(t).strip()
        if t and t not in out:
            out.append(t)
    out = out[:MAX_TAGS]
    try:
        jsonstore.write_json(POOL_FILE, {"tags": out})
    except Exception:
        pass
    return out


def list_tags() -> List[str]:
    return _load()


def add(tags) -> List[str]:
    """加一批标签（字符串或列表都行，也支持中文逗号/换行分隔）。"""
    import re

    if isinstance(tags, str):
        parts = re.split(r"[,\uff0c\n\r]+", tags)
    else:
        parts = list(tags or [])
    cur = _load()
    for t in parts:
        t = str(t).strip()
        if t and t not in cur:
            cur.append(t)
    return _save(cur)


def add_bulk(text: str) -> Dict[str, Any]:
    """
    批量录入：把一大段文字里的标签全提出来加进去。

    分隔符认：换行、英文逗号、中文逗号、顿号、分号、竖线、制表符。
    每行前面可能有人习惯写 "- " 或 "1. " 或 "#"，也一并去掉。
    太长的（超过 20 字）不当标签，避免把整段话塞进去。
    """
    import re as _re

    raw = str(text or "")
    parts = _re.split(r"[,\uff0c\u3001;\uff1b|\t\r\n]+", raw)
    cleaned: List[str] = []
    skipped: List[str] = []
    for p in parts:
        t = p.strip()
        t = _re.sub(r"^[\-\*\u2022#\d\.\)\u3001\s]+", "", t).strip()
        t = t.strip("#＃").strip()
        if not t:
            continue
        if len(t) > 20:
            skipped.append(t[:24])
            continue
        if t not in cleaned:
            cleaned.append(t)

    before = len(_load())
    tags = add(cleaned)
    return {"added": len(tags) - before, "total": len(tags), "tags": tags,
            "skipped": skipped[:5], "parsed": len(cleaned)}


def remove(tag: str) -> List[str]:
    t = str(tag or "").strip()
    return _save([x for x in _load() if x != t])


def set_tags(tags) -> List[str]:
    return _save(list(tags or []))


def reset() -> List[str]:
    return _save(list(DEFAULT_TAGS))


def merged(media_tags=None) -> List[str]:
    """标签池 + 素材库标签（去重，池子里的排前面）。"""
    out = _load()
    for t in (media_tags or []):
        t = str(t).strip()
        if t and t not in out:
            out.append(t)
    return out


def info() -> Dict[str, Any]:
    from core import media

    pool = _load()
    mtags: List[str] = []
    try:
        m = media.all_tags() or {}
        mtags = [str(x) for x in (m.get("tags") or [])]
    except Exception:
        mtags = []
    return {"tags": merged(mtags), "pool": pool, "media_tags": mtags,
            "max": MAX_TAGS, "file": str(POOL_FILE)}


def pick_random(n: int = 3) -> List[str]:
    """随机抽 n 个标签（不重复）。标签库空就用默认标签。"""
    import random
    pool = list(merged() or DEFAULT_TAGS)
    if not pool:
        return []
    n = max(0, min(int(n or 0), len(pool)))
    return random.sample(pool, n)
