# -*- coding: utf-8 -*-
"""选品车「目标抖音号」库 + 从目标号作品里轮换取音频

用户要求（2026-10-30）：
  · 选品车页填一个「目标抖音号」（对方的号，只看不改）
  · 所有分组都从这个号的**最新作品**开始取音频
  · 每条作品取一首不同的音频，取完了从头循环
  · 音频长度跟着成品时长走（成品 8 秒 → 音频也 8 秒）
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

FILE = config.DATA_DIR / "pickcart_targets.json"


# ----------------------------------------------------------------- 存储
def _read() -> Dict[str, Any]:
    try:
        if not FILE.is_file():
            return {"items": []}
        doc = json.loads(FILE.read_text(encoding="utf-8"))
        if isinstance(doc, list):
            return {"items": doc}
        if isinstance(doc, dict):
            doc.setdefault("items", [])
            return doc
        return {"items": []}
    except Exception:
        return {"items": []}


def _write(doc: Dict[str, Any]) -> None:
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(str(tmp), str(FILE))
    except Exception:
        pass


def list_targets() -> List[Dict[str, Any]]:
    return list(_read().get("items") or [])


def add_target(handle: str, nickname: str = "", douyin_id: str = "",
               home_url: str = "") -> Dict[str, Any]:
    handle = (handle or "").strip()
    if not handle:
        raise ValueError("目标抖音号不能为空")
    doc = _read()
    items = doc.setdefault("items", [])
    for it in items:
        if str(it.get("handle") or "").strip() == handle:
            it.update({"nickname": nickname or it.get("nickname") or "",
                       "douyin_id": douyin_id or it.get("douyin_id") or "",
                       "home_url": home_url or it.get("home_url") or "",
                       "saved_at": time.time()})
            _write(doc)
            return it
    it = {"handle": handle, "nickname": nickname, "douyin_id": douyin_id,
          "home_url": home_url, "saved_at": time.time(),
          "works": [], "cursor": 0}
    items.append(it)
    _write(doc)
    return it


def remove_target(handle: str) -> bool:
    doc = _read()
    items = doc.get("items") or []
    left = [x for x in items if str(x.get("handle") or "") != handle]
    if len(left) == len(items):
        return False
    doc["items"] = left
    _write(doc)
    return True


def get_target(handle: str) -> Optional[Dict[str, Any]]:
    for it in list_targets():
        if str(it.get("handle") or "") == handle:
            return it
    return None


def update_profile(handle: str, nickname: str = "", douyin_id: str = "",
                   home_url: str = "", avatar: str = "") -> None:
    """进主页时顺便把昵称/抖音号/头像补进库里。"""
    doc = _read()
    for it in doc.get("items") or []:
        if str(it.get("handle") or "") != handle:
            continue
        if nickname:
            it["nickname"] = nickname
        if douyin_id:
            it["douyin_id"] = douyin_id
        if home_url:
            it["home_url"] = home_url
        if avatar:
            it["avatar"] = avatar
        it["profile_at"] = time.time()
        _write(doc)
        return


def save_works(handle: str, works: List[Dict[str, Any]]) -> None:
    """把抓到的作品列表存下来（url/desc/id）。"""
    doc = _read()
    for it in doc.get("items") or []:
        if str(it.get("handle") or "") == handle:
            it["works"] = works
            it["works_at"] = time.time()
            _write(doc)
            return


def next_work(handle: str) -> Optional[Dict[str, Any]]:
    """按游标取下一首作品（取完从头循环）。"""
    doc = _read()
    for it in doc.get("items") or []:
        if str(it.get("handle") or "") != handle:
            continue
        works = it.get("works") or []
        if not works:
            return None
        i = int(it.get("cursor") or 0) % len(works)
        w = works[i]
        it["cursor"] = (i + 1) % len(works)
        _write(doc)
        return w
    return None


def list_merged() -> List[Dict[str, Any]]:
    """
    合并两个库：
      · fangpin_targets.json —— 仿品那边已经录好的（有头像/昵称）
      · pickcart_targets.json —— 选品车自己录的
    同一个抖音号以 fangpin 的为准（资料更全）。
    """
    out: Dict[str, Dict[str, Any]] = {}
    try:
        fp = config.DATA_DIR / "fangpin_targets.json"
        if fp.is_file():
            doc = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                for key, v in doc.items():
                    if not isinstance(v, dict):
                        continue
                    handle = str(v.get("douyin_id") or key or "").strip()
                    if not handle:
                        continue
                    out[handle] = {
                        "handle": handle,
                        "nickname": str(v.get("nickname") or ""),
                        "avatar": str(v.get("avatar") or ""),
                        "home_url": str(v.get("home_url") or ""),
                        "source": "fangpin",
                    }
    except Exception:
        pass
    for it in list_targets():
        handle = str(it.get("handle") or "").strip()
        if not handle:
            continue
        cur = out.get(handle) or {}
        cur.update({
            "handle": handle,
            "nickname": it.get("nickname") or cur.get("nickname") or "",
            "avatar": it.get("avatar") or cur.get("avatar") or "",
            "home_url": it.get("home_url") or cur.get("home_url") or "",
            "source": cur.get("source") or "pickcart",
            "works": it.get("works") or [],
        })
        out[handle] = cur
    return list(out.values())


def next_index(handle: str) -> int:
    """
    取「下一个要用第几个作品」的序号（持久化，跨任务/跨分组累加）。

    用户要求（2026-11-01）：第 1 条用第 1 个作品、第 2 条用第 2 个…
    以前这个序号是每次任务从 0 开始，所以每条都用第 1 个作品。
    """
    doc = _read()
    for it in doc.get("items") or []:
        if str(it.get("handle") or "") != handle:
            continue
        i = int(it.get("audio_seq") or 0)
        it["audio_seq"] = i + 1
        _write(doc)
        return i
    # ★ 库里没有这个号（比如只在仿品库里）→ 现场补一条，再从 0 开始
    doc.setdefault("items", []).append(
        {"handle": handle, "audio_seq": 1, "saved_at": time.time()})
    _write(doc)
    return 0


def save_seq(handle: str, seq: int) -> None:
    """把序号写回库里（下次任务接着往后用）。"""
    handle = str(handle or "").strip()
    if not handle:
        return
    doc = _read()
    for it in doc.get("items") or []:
        if str(it.get("handle") or "") == handle:
            it["audio_seq"] = int(seq)
            _write(doc)
            return
    doc.setdefault("items", []).append(
        {"handle": handle, "audio_seq": int(seq), "saved_at": time.time()})
    _write(doc)


