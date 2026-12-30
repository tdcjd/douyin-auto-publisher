# -*- coding: utf-8 -*-
"""审核台：AI 生成好的视频先存这里，人工点「发布」才去创作者中心。

用户要求（2026-11-01）：
  · 选品车勾「人工审核」后，作品做完（豆包+音频+时长/水印校验）就停在这里
  · 审核台卡片 = 视频 + 发布号 + 定时时间（可空=立即）+ 发布按钮
  · 点「取消」删视频和卡片；点「发布」按原参数发到对应发布号
  · 没有时间限制，重启软件后卡片还在
存哪里：
  · data/reviews/<id>.mp4     视频（不会被清理脚本删）
  · data/reviews.json         卡片信息
"""
from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

DIR = config.DATA_DIR / "reviews"
FILE = config.DATA_DIR / "reviews.json"

FIELDS = ("publish_id", "publish_name", "doubao_name", "group_no",
          "caption_lib", "tag_lib",
          # ★ 2026-11-17（工作台）：产物要能追溯是哪个全局预设做的
          "preset_id", "preset_name",
          "title", "caption", "tags", "cart", "short_title", "declare_ai",
          "product_url", "product_title", "product_id", "video_seconds", "duration",
          "created_at", "status", "error", "scheduled_at")


# ------------------------------------------------------------------ 基础读写
def ensure_dir() -> Path:
    DIR.mkdir(parents=True, exist_ok=True)
    return DIR


def _read() -> Dict[str, Any]:
    try:
        if not FILE.is_file():
            return {"items": []}
        doc = json.loads(FILE.read_text(encoding="utf-8"))
        if isinstance(doc, list):
            return {"items": doc}
        doc.setdefault("items", [])
        return doc
    except Exception:
        return {"items": []}


def _write(doc: Dict[str, Any]) -> None:
    ensure_dir()
    tmp = FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(FILE))


# ------------------------------------------------------------------ 增删查
def list_items(publish_id: str = "") -> List[Dict[str, Any]]:
    """审核台卡片列表（最新在前）。

    ★ 2026-11-17（工作台）：传 publish_id 就只返回**这个发布账号**的，
      工作台每个账号的审核台就是这么过滤的。
      不传 = 原来的全局审核台，行为不变。
    """
    items = [x for x in (_read().get("items") or []) if isinstance(x, dict)]
    items.sort(key=lambda x: float(x.get("created_at") or 0), reverse=True)
    want = str(publish_id or "").strip()
    out = []
    for it in items:
        v = Path(str(it.get("video") or ""))
        if not v.is_file():
            continue
        if want and str(it.get("publish_id") or "") != want:
            continue
        it = dict(it)
        it["size"] = v.stat().st_size
        it["video_url"] = "/api/reviews/%s/video" % it.get("id")
        out.append(it)
    return out


def counts_by_publish() -> Dict[str, int]:
    """每个发布账号名下有多少条待审视频（左列账号列表显示数字用）。"""
    out: Dict[str, int] = {}
    for it in list_items():
        pid = str(it.get("publish_id") or "")
        if not pid:
            continue
        out[pid] = int(out.get(pid) or 0) + 1
    return out


def get(rid: str) -> Optional[Dict[str, Any]]:
    for it in _read().get("items") or []:
        if str(it.get("id")) == str(rid):
            return it
    return None


def add(video_path: str, **kw) -> Dict[str, Any]:
    ensure_dir()
    rid = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    src = Path(str(video_path))
    dst = DIR / (rid + (src.suffix or ".mp4"))
    shutil.copy2(str(src), str(dst))
    it = {"id": rid, "video": str(dst), "created_at": time.time(),
          "status": "pending", "error": "", "scheduled_at": 0}
    for k in FIELDS:
        if k in kw:
            it[k] = kw[k]
    doc = _read()
    doc.setdefault("items", []).append(it)
    _write(doc)
    return it


def set_status(rid: str, status: str, error: str = "") -> None:
    doc = _read()
    for it in doc.get("items") or []:
        if str(it.get("id")) == str(rid):
            it["status"] = status
            it["error"] = error
            if status == "publishing":
                it["publish_started_at"] = time.time()
            _write(doc)
            return


def set_scheduled(rid: str, ts: float) -> None:
    doc = _read()
    for it in doc.get("items") or []:
        if str(it.get("id")) == str(rid):
            it["scheduled_at"] = float(ts or 0)
            _write(doc)
            return


def remove(rid: str, keep_file: bool = False) -> bool:
    doc = _read()
    items = doc.get("items") or []
    left = []
    gone = None
    for it in items:
        if str(it.get("id")) == str(rid):
            gone = it
            continue
        left.append(it)
    if gone is None:
        return False
    doc["items"] = left
    _write(doc)
    if not keep_file:
        try:
            v = Path(str(gone.get("video") or ""))
            if v.is_file() and DIR in v.parents:
                v.unlink()
        except Exception:
            pass
    return True


# ------------------------------------------------------------------ 多发布号
def publishes(rid: str) -> List[Dict[str, Any]]:
    it = get(rid) or {}
    return list(it.get("publishes") or [])


def add_publish(rid: str, publish_id: str, publish_name: str = "",
                at_ts: float = 0) -> Dict[str, Any]:
    """给这条视频加一条"发到某个号"的记录（同一个号可以再来一次）。"""
    doc = _read()
    for it in doc.get("items") or []:
        if str(it.get("id")) != str(rid):
            continue
        lst = it.setdefault("publishes", [])
        ent = {"publish_id": publish_id, "publish_name": publish_name,
               "at": float(at_ts or 0), "status": "queued",
               "error": "", "job_id": "", "ts": time.time()}
        lst.append(ent)
        _write(doc)
        return ent
    return {}


def set_publish(rid: str, index: int, **kw) -> None:
    doc = _read()
    for it in doc.get("items") or []:
        if str(it.get("id")) != str(rid):
            continue
        lst = it.get("publishes") or []
        if 0 <= index < len(lst):
            lst[index].update(kw)
            _write(doc)
        return


def running_jobs(rid: str) -> List[str]:
    return [str(x.get("job_id") or "") for x in publishes(rid)
            if str(x.get("job_id") or "") and x.get("status") in ("queued", "publishing")]


def remove_publish(rid: str, index: int) -> bool:
    """删掉卡片上第 index 条「发到某个号」的记录（视频和卡片都保留）。"""
    doc = _read()
    for it in doc.get("items") or []:
        if str(it.get("id")) != str(rid):
            continue
        lst = it.get("publishes") or []
        if 0 <= index < len(lst):
            del lst[index]
            _write(doc)
            return True
        return False
    return False


def get_publish(rid: str, index: int):
    for it in _read().get("items") or []:
        if str(it.get("id")) != str(rid):
            continue
        lst = it.get("publishes") or []
        if 0 <= index < len(lst):
            return lst[index]
        return None
    return None


def set_fields(rid: str, **kw) -> None:
    """更新卡片上的字段（比如 caption_lib / tag_lib）。"""
    doc = _read()
    for it in doc.get("items") or []:
        if str(it.get("id")) != str(rid):
            continue
        for k, v in kw.items():
            if k in FIELDS:
                it[k] = v
        _write(doc)
        return
