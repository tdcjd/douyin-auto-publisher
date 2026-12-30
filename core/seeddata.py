# -*- coding: utf-8 -*-
"""出厂数据：把包里自带的「作品简介文案库」「标签库」放进 data。

用户要求（2026-10-30）：发给朋友的压缩包里要带上文案素材和标签库，
否则他那边「随机作品简介」是空的、标签也只有 10 个默认值。
规则：只在 data 里**缺失**时复制，不覆盖用户自己改过的。
"""
from __future__ import annotations

import sys
from pathlib import Path


def _candidates() -> list:
    out = []
    try:
        import config
        out.append(Path(config.ROOT) / "seed")
    except Exception:
        pass
    try:
        base = Path(getattr(sys, "_MEIPASS", "")) if getattr(sys, "frozen", False) else None
        if base:
            out.append(base / "seed")
            out.append(base.parent / "seed")      # onedir: 与 exe 同级的 seed 文件夹
    except Exception:
        pass
    out.append(Path.cwd() / "seed")
    return out


def seed_into_data(log=None) -> int:
    """把 seed 里的文件复制到 data（缺失才复制）。返回复制了几个。"""
    names = ("仿品文案.txt", "tag_pool.json")
    try:
        import config
        data = Path(config.DATA_DIR)
    except Exception:
        return 0
    copied = 0
    # ★ 文案库 / 标签库（可以有多套，整目录带过去）
    try:
        for d in _candidates():
            lib = d / "libraries"
            if not lib.is_dir():
                continue
            for sub in ("captions", "tags"):
                src_dir = lib / sub
                if not src_dir.is_dir():
                    continue
                dst_dir = data / "libraries" / sub
                dst_dir.mkdir(parents=True, exist_ok=True)
                for f in src_dir.rglob("*"):
                    if not f.is_file():
                        continue
                    dst = dst_dir / f.name
                    if not dst.exists():
                        try:
                            dst.write_bytes(f.read_bytes())
                            copied += 1
                            if log:
                                log("  已放入出厂数据：libraries/%s/%s" % (sub, f.name))
                        except Exception:
                            pass
    except Exception:
        pass

    for d in _candidates():
        if not d.is_dir():
            continue
        for name in names:
            src = d / name
            dst = data / name
            if src.is_file() and not dst.exists():
                try:
                    data.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(src.read_bytes())
                    copied += 1
                    if log:
                        log("  已放入出厂数据：%s" % name)
                except Exception:
                    pass
    return copied
