# -*- coding: utf-8 -*-
"""
文案 / 标题模板库 —— 和「常用问题」同一套思路，但按**品类**管理、可以带占位符。

存在 data/templates.json。结构：
  { "items": [ {"id","kind","category","text","created_at","used"} ] }

kind:  title=标题模板 / caption=正文文案 / tag=话题标签组
category: 随便起，比如「女装」「童装」「通用」
占位符：用 {关键词} {商品名} {价格} 之类，智能体生成时会替换。
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

import config

KINDS = ("title", "caption", "tag")
KIND_LABELS = {"title": "标题", "caption": "正文文案", "tag": "话题标签"}

DEFAULT_ITEMS = [
    {"kind": "title", "category": "通用",
     "text": "{商品名}｜{卖点}，{人群}都爱"},
    {"kind": "title", "category": "通用",
     "text": "别再乱买了！{商品名}这样选才对"},
    {"kind": "caption", "category": "通用",
     "text": "{商品名}真的绝了，{卖点}。\n"
             "我自己用了{天数}天，{真实感受}。\n"
             "有需要的姐妹看左下角～"},
    {"kind": "tag", "category": "通用", "text": "好物推荐 种草 必备"},
]


def _path():
    config.ensure_dirs()
    return config.DATA_DIR / "templates.json"


def _load() -> Dict[str, Any]:
    f = _path()
    if not f.is_file():
        data = {"items": [
            {"id": "tpl_%d" % i, "kind": it["kind"], "category": it["category"],
             "text": it["text"], "created_at": time.time(), "used": 0}
            for i, it in enumerate(DEFAULT_ITEMS, 1)]}
        _save(data)
        return data
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError
        return data
    except Exception:
        return {"items": []}


def _save(data: Dict[str, Any]) -> None:
    from core import jsonstore
    jsonstore.write_json(_path(), data)


def list_templates(kind: str = "", category: str = "") -> List[Dict[str, Any]]:
    items = _load().get("items") or []
    if kind:
        items = [x for x in items if x.get("kind") == kind]
    if category:
        items = [x for x in items if (x.get("category") or "") == category]
    return sorted(items, key=lambda x: (-(x.get("used") or 0), x.get("created_at") or 0))


def categories() -> List[Dict[str, Any]]:
    """有哪些品类、各有多少条。"""
    counter: Dict[str, int] = {}
    for it in (_load().get("items") or []):
        c = (it.get("category") or "未分类").strip()
        counter[c] = counter.get(c, 0) + 1
    return [{"category": k, "count": v}
            for k, v in sorted(counter.items(), key=lambda kv: -kv[1])]


def add_template(text: str, kind: str = "title", category: str = "通用") -> Dict[str, Any]:
    text = (text or "").strip()
    if not text:
        raise ValueError("内容不能为空")
    kind = kind if kind in KINDS else "title"
    data = _load()
    items = data.get("items") or []
    for it in items:
        if it.get("text", "").strip() == text and it.get("kind") == kind:
            return it
    item = {"id": "tpl_%d" % int(time.time() * 1000), "kind": kind,
            "category": (category or "通用").strip()[:24],
            "text": text, "created_at": time.time(), "used": 0}
    items.append(item)
    data["items"] = items
    _save(data)
    return item


def remove_template(tpl_id: str = "", text: str = "", index: int = 0) -> bool:
    data = _load()
    items = data.get("items") or []
    before = len(items)
    if tpl_id:
        items = [x for x in items if str(x.get("id")) != str(tpl_id)]
    elif text:
        t = text.strip()
        items = [x for x in items if str(x.get("text", "")).strip() != t]
    elif index:
        items = [x for i, x in enumerate(items, 1) if i != int(index)]
    else:
        return False
    if len(items) == before:
        return False
    data["items"] = items
    _save(data)
    return True


def bump_used(tpl_id: str) -> None:
    """用过一次就 +1（列表里常用的排前面）。"""
    data = _load()
    for it in (data.get("items") or []):
        if str(it.get("id")) == str(tpl_id):
            it["used"] = int(it.get("used") or 0) + 1
            break
    _save(data)


def render(text: str, **kw) -> str:
    """把 {关键词} 之类替换掉。没给的值原样留着，方便用户自己补。"""
    out = text or ""
    for k, v in (kw or {}).items():
        out = out.replace("{%s}" % k, str(v))
    return out
