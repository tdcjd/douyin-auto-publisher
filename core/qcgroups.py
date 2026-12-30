# -*- coding: utf-8 -*-
"""千川分组 + 目标千川号库（用户新版页面用）

data/qc_groups.json
  {"items": [{id, qc_account_id, qc_name, target_nickname, target_douyin_id,
              roi, budget, created_at}]}
data/qc_targets.json
  {"items": [{nickname, douyin_id, saved_at}]}
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

GROUPS = config.DATA_DIR / "qc_groups.json"
TARGETS = config.DATA_DIR / "qc_targets.json"


def _read(p: Path) -> Dict[str, Any]:
    try:
        if not p.is_file():
            return {"items": []}
        doc = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(doc, list):
            return {"items": doc}
        doc.setdefault("items", [])
        return doc
    except Exception:
        return {"items": []}


def _write(p: Path, doc: Dict[str, Any]) -> None:
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(p))
    except Exception:
        pass


# ------------------------------------------------------------------ 分组
def list_groups() -> List[Dict[str, Any]]:
    items = [x for x in (_read(GROUPS).get("items") or []) if isinstance(x, dict)]
    items.sort(key=lambda x: float(x.get("created_at") or 0))
    return items


def get_group(gid: str) -> Optional[Dict[str, Any]]:
    for it in list_groups():
        if str(it.get("id")) == str(gid):
            return it
    return None


def add_group(qc_account_id: str, qc_name: str = "",
              target_nickname: str = "", target_douyin_id: str = "",
              roi: float = 0, budget: float = 0,
              count: int = 1) -> Dict[str, Any]:
    doc = _read(GROUPS)
    it = {
        "id": "g" + uuid.uuid4().hex[:8],
        "name": "",           # 自定义组名（用户可改）
        "qc_account_id": str(qc_account_id or "").strip(),
        "qc_name": str(qc_name or "").strip(),
        "target_nickname": str(target_nickname or "").strip(),
        "target_douyin_id": str(target_douyin_id or "").strip(),
        "count": max(1, int(count or 1)),   # 这一组要投几个商品
        "roi": float(roi or 0),
        "budget": float(budget or 0),
        "created_at": time.time(),
    }
    doc.setdefault("items", []).append(it)
    _write(GROUPS, doc)
    return it


def update_group(gid: str, **kw) -> Optional[Dict[str, Any]]:
    doc = _read(GROUPS)
    for it in doc.get("items") or []:
        if str(it.get("id")) != str(gid):
            continue
        for k in ("name", "qc_account_id", "qc_name", "target_nickname",
                  "target_douyin_id", "roi", "budget", "count"):
            if k in kw and kw[k] is not None:
                it[k] = kw[k]
        _write(GROUPS, doc)
        return it
    return None


def remove_group(gid: str) -> bool:
    doc = _read(GROUPS)
    items = doc.get("items") or []
    left = [x for x in items if str(x.get("id")) != str(gid)]
    if len(left) == len(items):
        return False
    doc["items"] = left
    _write(GROUPS, doc)
    return True


# ------------------------------------------------------------------ 目标千川号库
def list_targets() -> List[Dict[str, Any]]:
    items = [x for x in (_read(TARGETS).get("items") or []) if isinstance(x, dict)]
    items.sort(key=lambda x: float(x.get("saved_at") or 0), reverse=True)
    return items


def add_target(nickname: str, douyin_id: str = "") -> Dict[str, Any]:
    nickname = str(nickname or "").strip()
    douyin_id = str(douyin_id or "").strip()
    if not nickname and not douyin_id:
        raise ValueError("目标千川号昵称和抖音号至少填一个")
    doc = _read(TARGETS)
    items = doc.setdefault("items", [])
    for it in items:
        if (nickname and it.get("nickname") == nickname) or \
           (douyin_id and it.get("douyin_id") == douyin_id):
            it["nickname"] = nickname or it.get("nickname") or ""
            it["douyin_id"] = douyin_id or it.get("douyin_id") or ""
            it["saved_at"] = time.time()
            _write(TARGETS, doc)
            return it
    it = {"nickname": nickname, "douyin_id": douyin_id, "saved_at": time.time()}
    items.append(it)
    _write(TARGETS, doc)
    return it


def remove_target(nickname: str = "", douyin_id: str = "") -> bool:
    doc = _read(TARGETS)
    items = doc.get("items") or []
    left = []
    hit = False
    for it in items:
        if (nickname and it.get("nickname") == nickname) or \
           (douyin_id and it.get("douyin_id") == douyin_id):
            hit = True
            continue
        left.append(it)
    if not hit:
        return False
    doc["items"] = left
    _write(TARGETS, doc)
    return True
