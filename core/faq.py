# -*- coding: utf-8 -*-
"""
常用问题库 —— 存在 data/faq.json，跟着用户数据走（更新软件不会丢）。

智能体可以增删（用户说「把这条记成常用问题」「删掉第 N 条」），
界面上点一下就填进输入框。
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List

import config

DEFAULT_FAQ = [
    "用库里所有账号把这个作品发出去，标题文案你随机生成",
    "随机挑 3 个账号发布刚上传的作品，标题文案你自己想",
    "用串行方式（一个发完再发下一个）把作品发到所有账号",
    "看看库里现在有哪些账号，登录状态怎么样",
    "给这个作品挂上购物车，商品链接是：",
    "检查更新",
]


def _path():
    config.ensure_dirs()
    return config.DATA_DIR / "faq.json"


def _load() -> Dict[str, Any]:
    f = _path()
    if not f.is_file():
        data = {"items": [{"id": "faq_%d" % i, "text": t, "created_at": time.time()}
                          for i, t in enumerate(DEFAULT_FAQ, 1)]}
        _save(data)
        return data
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError("格式不对")
        return data
    except Exception:
        return {"items": []}


def _save(data: Dict[str, Any]) -> None:
    from core import jsonstore
    jsonstore.write_json(_path(), data)


def list_faq() -> List[Dict[str, Any]]:
    return list(_load().get("items") or [])


def add_faq(text: str) -> Dict[str, Any]:
    text = (text or "").strip()
    if not text:
        raise ValueError("内容不能为空")
    data = _load()
    items = data.get("items") or []
    for it in items:                      # 重复就不再加
        if str(it.get("text", "")).strip() == text:
            return it
    item = {"id": "faq_%d" % int(time.time() * 1000), "text": text, "created_at": time.time()}
    items.append(item)
    data["items"] = items
    _save(data)
    return item


def remove_faq(faq_id: str = "", text: str = "", index: int = 0) -> bool:
    """按 id / 文字内容 / 序号（从 1 开始）删。"""
    data = _load()
    items = data.get("items") or []
    before = len(items)

    if faq_id:
        items = [it for it in items if str(it.get("id")) != str(faq_id)]
    elif text:
        t = text.strip()
        items = [it for it in items if str(it.get("text", "")).strip() != t]
    elif index:
        items = [it for i, it in enumerate(items, 1) if i != int(index)]
    else:
        return False

    if len(items) == before:
        return False
    data["items"] = items
    _save(data)
    return True


def clear_faq() -> int:
    data = _load()
    n = len(data.get("items") or [])
    data["items"] = []
    _save(data)
    return n
