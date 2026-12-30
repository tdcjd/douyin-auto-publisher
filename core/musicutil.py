# -*- coding: utf-8 -*-
"""
背景音乐参数的归一化。

⚠ 为什么要有这个文件：我给前端定的契约是
    {"music_mode": "none|hot|search|upload", "music_keyword": "...", "music_file": "..."}
但后端内部用的是
    {"music": "歌名", "music_hot": true/false, "music_file": "路径"}
两边名字不一样。与其改一边（改了另一边的测试就白做了），
不如**两边都认** —— 这里做一次归一化，谁传哪种都行。
"""

from __future__ import annotations

from typing import Any, Dict


def norm_music(d: Dict[str, Any]) -> Dict[str, Any]:
    """
    把"前端那种"（music_mode/music_keyword）和"后端那种"（music/music_hot）
    统一成后端用的三个字段：music / music_file / music_hot。

    返回 {"music": str, "music_file": str, "music_hot": bool}。
    """
    d = d or {}

    mode = str(d.get("music_mode") or "").strip().lower()
    keyword = str(d.get("music_keyword") or d.get("music") or "").strip()
    mfile = str(d.get("music_file") or "").strip()

    # 显式的 music_hot 优先（后端/智能体用的是这个）
    hot = d.get("music_hot")
    if hot is None:
        hot = (mode == "hot")
    else:
        hot = bool(hot)

    # mode 说了算：search 用关键词，upload 用文件，none 什么都不配
    if mode == "none":
        keyword, mfile, hot = "", "", False
    elif mode == "hot":
        keyword, mfile, hot = "", "", True
    elif mode == "search":
        mfile, hot = "", False
    elif mode == "upload":
        keyword, hot = "", False
    else:
        # 没给 mode（老调用方/智能体直接给 music）：按给了什么推断
        if keyword:
            hot = False
        elif mfile:
            keyword, hot = "", False

    return {"music": keyword, "music_file": mfile, "music_hot": hot}


def music_log_text(music: str, music_file: str, music_hot: bool) -> str:
    """给日志/界面用的一句话说明。"""
    if music_hot:
        return "用发布页的热门音乐"
    if music:
        return "搜「%s」" % music
    if music_file:
        import os

        return "上传 %s" % os.path.basename(music_file)
    return "不配音乐"
