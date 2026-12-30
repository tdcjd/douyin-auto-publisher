# -*- coding: utf-8 -*-
"""
商品链接库 —— 把选品抓到的商品链接单独存起来，方便复制使用。

存 data/links.json，每条记录：
  {id, url, title, price, keyword, sales, image, created_at}
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from typing import Any, Dict, List

import config

_LOCK = threading.Lock()


def _path():
    config.ensure_dirs()
    return config.DATA_DIR / "links.json"


def _read() -> List[Dict[str, Any]]:
    try:
        p = _path()
        if not p.is_file():
            return []
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _write(items: List[Dict[str, Any]]) -> None:
    try:
        _path().write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def list_links(keyword: str = "", limit: int = 200) -> List[Dict[str, Any]]:
    items = _read()
    if keyword:
        items = [i for i in items if keyword in (i.get("keyword") or "") or keyword in (i.get("title") or "")]
    return items[:limit]


def add_link(url: str, title: str = "", price: str = "", keyword: str = "",
             sales: str = "", image: str = "", image_url: str = "") -> Dict[str, Any]:
    url = (url or "").strip()
    if not url:
        raise ValueError("链接不能为空")
    with _LOCK:
        items = _read()
        for it in items:                    # 已存在就不重复加，只补信息
            if it.get("url") == url:
                for k, v in (("title", title), ("price", price), ("keyword", keyword),
                             ("sales", sales), ("image", image), ("image_url", image_url)):
                    if v and not it.get(k):
                        it[k] = v
                _write(items)
                return it
        item = {
            "id": "lnk_" + uuid.uuid4().hex[:8],
            "url": url,
            "title": title,
            "price": price,
            "keyword": keyword,
            "sales": sales,
            "image": image,
            "image_url": image_url,
            "created_at": time.time(),
        }
        items.insert(0, item)
        _write(items[:500])
        return item


def remove_link(link_id: str = "", url: str = "") -> int:
    with _LOCK:
        items = _read()
        keep = [i for i in items if i.get("id") != link_id and i.get("url") != url]
        removed = len(items) - len(keep)
        _write(keep)
        return removed


def clear_links() -> int:
    with _LOCK:
        items = _read()
        _write([])
        return len(items)
