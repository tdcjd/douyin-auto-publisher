# -*- coding: utf-8 -*-
"""选品车批次：存「从选品车抓下来的商品」（图 + 链接）。

数据文件：data/pickcart.json
图片目录：data/pickcart_img/
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

FILE = config.DATA_DIR / "pickcart.json"
IMG_DIR = config.DATA_DIR / "pickcart_img"


def _load() -> Dict[str, Any]:
    try:
        raw = json.loads(FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("sets"), list):
            return raw
    except Exception:
        pass
    return {"sets": []}


def _save(doc: Dict[str, Any]) -> None:
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(FILE)
    except Exception:
        pass


def list_sets(limit: int = 30) -> List[Dict[str, Any]]:
    doc = _load()
    sets = doc.get("sets") or []
    out = []
    for s in sets[:limit]:
        out.append({"id": s.get("id"), "title": s.get("title"),
                    "created_at": s.get("created_at"),
                    "count": len(s.get("items") or []),
                    "account": s.get("account") or "",
                    # ★ 2026-11-17（工作台）：池子的来源/关键词/价格/销量
                    "meta": s.get("meta") or {},
                    "source": (s.get("meta") or {}).get("source") or ""})
    return out


def get(set_id: str) -> Optional[Dict[str, Any]]:
    for s in (_load().get("sets") or []):
        if s.get("id") == set_id:
            return s
    return None


def new_set_id(title: str = "") -> str:
    return "cart_%s" % time.strftime("%Y%m%d_%H%M%S")


def add_set(title: str, items: List[Dict[str, Any]],
            account: str = "", meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    doc = _load()
    sid = new_set_id(title)
    s = {"id": sid, "title": title or ("选品车 " + time.strftime("%m-%d %H:%M")),
         "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
         "account": account, "items": items,
         # ★ 2026-11-17：工作台的池子信息（来源 / 关键词 / 价格 / 销量）
         "meta": dict(meta or {})}
    doc.setdefault("sets", []).insert(0, s)
    doc["sets"] = doc["sets"][:50]
    _save(doc)
    return s


def rename(set_id: str, title: str) -> bool:
    """给池子改个名字（工作台里"分组/种类"要好认）。"""
    doc = _load()
    for s in (doc.get("sets") or []):
        if s.get("id") != set_id:
            continue
        s["title"] = (title or "").strip()[:40] or s.get("title")
        _save(doc)
        return True
    return False


def _drop_local_images(items: List[Dict[str, Any]]) -> int:
    """
    删掉这些商品对应的**本地图片**（只删 data/picks/img 下的，外链不动）。

    为什么：工作台/选品车抓取会把商品图下载到 data/picks/img，
    删池子/删商品时不清理的话，图会一直堆着（几十个池子就是几百张）。
    """
    gone = 0
    try:
        from core import picks as _picks
        img_dir = _picks.IMG_DIR.resolve()
    except Exception:
        return 0
    for it in (items or []):
        try:
            p = str(it.get("image") or "").strip()
            if not p or p.startswith("http"):
                continue
            fp = Path(p).resolve()
            if fp.is_file() and img_dir in fp.parents:
                fp.unlink()
                gone += 1
        except Exception:
            continue
    return gone


def delete(set_id: str) -> bool:
    doc = _load()
    gone_set = None
    before = len(doc.get("sets") or [])
    kept = []
    for s in (doc.get("sets") or []):
        if s.get("id") == set_id:
            gone_set = s
            continue
        kept.append(s)
    doc["sets"] = kept
    _save(doc)
    # ★ 2026-11-17：池子删了，它下载到本地的商品图也一起删
    if gone_set:
        _drop_local_images(gone_set.get("items") or [])
    return len(kept) < before


def latest() -> Optional[Dict[str, Any]]:
    sets = _load().get("sets") or []
    return sets[0] if sets else None

def remove_item(set_id: str, index: int = -1, product_id: str = "") -> bool:
    """从某一批里删掉一个商品（按序号或商品 ID），顺手删它的本地图。"""
    doc = _load()
    for s in (doc.get("sets") or []):
        if s.get("id") != set_id:
            continue
        items = s.get("items") or []
        before = len(items)
        removed = []
        if product_id:
            removed = [x for x in items
                       if str(x.get("product_id") or "") == product_id]
            items = [x for x in items
                     if str(x.get("product_id") or "") != product_id]
        elif 0 <= index < len(items):
            removed = [items.pop(index)]
        else:
            return False
        s["items"] = items
        _save(doc)
        if removed:
            _drop_local_images(removed)
        return len(items) < before
    return False

