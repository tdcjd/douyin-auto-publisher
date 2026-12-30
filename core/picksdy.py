# -*- coding: utf-8 -*-
"""选品用过的抖音号：记头像 + 昵称，选品页点一下就能录入。

数据文件：data/picks_douyin_accounts.json
头像目录：data/picks_dy_avatars/
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List

import config

FILE = config.DATA_DIR / "picks_douyin_accounts.json"
AVATAR_DIR = config.DATA_DIR / "picks_dy_avatars"


def _load() -> List[Dict[str, Any]]:
    try:
        raw = json.loads(FILE.read_text(encoding="utf-8"))
        items = raw.get("items") if isinstance(raw, dict) else raw
        if isinstance(items, list):
            return [x for x in items if isinstance(x, dict)]
    except Exception:
        pass
    return []


def _save(items: List[Dict[str, Any]]) -> None:
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"items": items}, ensure_ascii=False,
                                  indent=2), encoding="utf-8")
        tmp.replace(FILE)
    except Exception:
        pass


def list_all() -> List[Dict[str, Any]]:
    """按最近使用时间倒序。"""
    items = _load()
    items.sort(key=lambda x: float(x.get("last_used") or 0), reverse=True)
    return items


def _copy_avatar(douyin_id: str, src: str) -> str:
    """把抓到的头像拷进自己的目录，返回文件名（失败返回空）。"""
    if not src:
        return ""
    src_path = Path(src)
    try:
        if not src_path.is_file():
            return ""
        AVATAR_DIR.mkdir(parents=True, exist_ok=True)
        ext = src_path.suffix.lower() or ".jpg"
        name = "%s%s" % (str(douyin_id).strip()[:40].replace("/", "_"), ext)
        dst = AVATAR_DIR / name
        shutil.copyfile(str(src_path), str(dst))
        return dst.name
    except Exception:
        return ""


def touch(douyin_id: str, nickname: str = "", avatar_file: str = "") -> Dict[str, Any]:
    """记一次使用：没有就新增，有就更新昵称/头像/时间/次数。"""
    did = str(douyin_id or "").strip()
    if not did:
        return {}
    items = _load()
    now = time.time()
    hit = None
    for it in items:
        if str(it.get("id") or "") == did:
            hit = it
            break
    av = _copy_avatar(did, avatar_file)
    if hit is None:
        hit = {"id": did, "nickname": "", "avatar": "", "uses": 0,
               "last_used": 0, "created_at": now}
        items.append(hit)
    if nickname:
        hit["nickname"] = str(nickname)[:40]
    if av:
        hit["avatar"] = av
    hit["uses"] = int(hit.get("uses") or 0) + 1
    hit["last_used"] = now
    _save(items)
    return hit


def remove(douyin_id: str) -> bool:
    did = str(douyin_id or "").strip()
    items = _load()
    left = [x for x in items if str(x.get("id") or "") != did]
    if len(left) == len(items):
        return False
    _save(left)
    return True


def avatar_path(name: str) -> Path:
    """安全地取头像文件路径（只允许纯文件名）。"""
    base = Path(name).name
    if not base:
        return Path("")
    return AVATAR_DIR / base
