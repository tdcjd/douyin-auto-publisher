# -*- coding: utf-8 -*-
"""文案库 / 标签库（可多套）：
   data/libraries/captions/<名字>.txt     一行一条文案
   data/libraries/tags/<名字>.json        ["标签1", "标签2", ...]
   兼容旧文件：data/仿品文案.txt、data/tag_pool.json（首次自动迁移成一套）
"""
from __future__ import annotations

import json
import os
import random
import time
from pathlib import Path
from typing import Any, Dict, List

import config

ROOT = config.DATA_DIR / "libraries"
CAP_DIR = ROOT / "captions"
TAG_DIR = ROOT / "tags"

CAPTION_SAMPLES = {
    "衣服文案": [
        "关于爱情，我终于想明白了几件事。爱情可以被解释，但永远无法被解释完。",
        "人这一生，最难得的不是看清别人，而是接纳人性的复杂。",
        "以后，除了变好和赚钱，与自己无关的事，不要问、不要说，把心思收回。",
        "穿得好看不是为了取悦谁，是为了自己出门时那点底气。",
        "这件衣服的版型真的挑不出毛病，配裤子配裙子都好看。",
    ],
    "食品文案": [
        "一口下去，是会记很久的味道。",
        "好吃这件事，嘴巴最诚实，回购才是最真的评价。",
        "配料表干净，吃着放心，家里老人小孩都能吃。",
        "开袋就能吃，追剧、加班、出门带着都方便。",
        "不甜不腻，刚刚好的口感，吃完还想再来一个。",
        "这个味道让我想起小时候，简单但很满足。",
        "分量足、价格实在，日常囤着不心疼。",
        "冷着吃清爽，热一下更香，怎么吃都合适。",
    ],
}

TAG_SAMPLES = {
    "穿搭标签": ["好物推荐", "穿搭", "秋冬穿搭", "显瘦", "日常分享", "种草", "必买", "高级感"],
    "食品标签": ["美食分享", "好吃推荐", "零食", "居家好物", "试吃", "囤货", "减脂餐", "下饭菜"],
}


def _ensure() -> None:
    CAP_DIR.mkdir(parents=True, exist_ok=True)
    TAG_DIR.mkdir(parents=True, exist_ok=True)


def _migrate() -> None:
    """把旧的两个文件迁成一套库（只做一次）。"""
    _ensure()
    try:
        old_cap = config.DATA_DIR / "仿品文案.txt"
        dst = CAP_DIR / "衣服文案.txt"
        if old_cap.is_file() and not dst.exists():
            dst.write_bytes(old_cap.read_bytes())
    except Exception:
        pass
    try:
        old_tag = config.DATA_DIR / "tag_pool.json"
        dst2 = TAG_DIR / "穿搭标签.json"
        if old_tag.is_file() and not dst2.exists():
            doc = json.loads(old_tag.read_text(encoding="utf-8"))
            tags = doc.get("tags") if isinstance(doc, dict) else doc
            if isinstance(tags, list) and tags:
                dst2.write_text(json.dumps(tags, ensure_ascii=False, indent=2),
                                encoding="utf-8")
    except Exception:
        pass
    # 出厂示例（缺就补，不覆盖）
    for name, lines in CAPTION_SAMPLES.items():
        f = CAP_DIR / (name + ".txt")
        if not f.exists():
            f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for name, tags in TAG_SAMPLES.items():
        f = TAG_DIR / (name + ".json")
        if not f.exists():
            f.write_text(json.dumps(tags, ensure_ascii=False, indent=2),
                         encoding="utf-8")


def list_captions() -> List[str]:
    _migrate()
    return sorted(p.stem for p in CAP_DIR.glob("*.txt"))


def list_tags() -> List[str]:
    _migrate()
    return sorted(p.stem for p in TAG_DIR.glob("*.json"))


def caption_lines(name: str) -> List[str]:
    _migrate()
    if not name:
        return []
    f = CAP_DIR / (name + ".txt")
    if not f.is_file():
        return []
    out = []
    for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
        s = ln.strip().lstrip("\ufeff")
        if s and not s.startswith("#"):
            out.append(s)
    return out


def tag_list(name: str) -> List[str]:
    _migrate()
    if not name:
        return []
    f = TAG_DIR / (name + ".json")
    if not f.is_file():
        return []
    try:
        doc = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return []
    tags = doc.get("tags") if isinstance(doc, dict) else doc
    if not isinstance(tags, list):
        return []
    return [str(t).strip().lstrip("#") for t in tags if str(t).strip()]


def pick_caption(name: str, fallback: str = "") -> str:
    lines = caption_lines(name)
    if not lines:
        return fallback
    return random.choice(lines)


def pick_tags(name: str, n: int = 3, fallback: List[str] = None) -> List[str]:
    tags = tag_list(name)
    if not tags:
        return list(fallback or [])
    n = max(0, min(int(n or 0), len(tags)))
    return random.sample(tags, n)


def save_captions(name: str, text: str) -> None:
    _migrate()
    name = (name or "").strip() or "未命名文案"
    (CAP_DIR / (name + ".txt")).write_text(text or "", encoding="utf-8")


def save_tags(name: str, tags: List[str]) -> None:
    _migrate()
    name = (name or "").strip() or "未命名标签"
    clean = []
    for t in tags or []:
        t = str(t).strip().lstrip("#")
        if t and t not in clean:
            clean.append(t)
    (TAG_DIR / (name + ".json")).write_text(
        json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")


def delete(kind: str, name: str) -> bool:
    _migrate()
    f = (CAP_DIR if kind == "captions" else TAG_DIR) / (
        (name or "") + (".txt" if kind == "captions" else ".json"))
    try:
        if f.is_file():
            f.unlink()
            return True
    except Exception:
        pass
    return False
