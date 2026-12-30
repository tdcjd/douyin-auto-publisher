# -*- coding: utf-8 -*-
"""
自动清理（安全规则）。

只做这几件事，**绝不碰账号数据（data/profiles、data/trash）**：
  ① picks/img 里**没有被任何批次引用**的图片 —— 纯孤儿，删了不影响任何东西
  ② data/tmp 里超过 1 天的临时文件
  ③ **绝不碰 data/reviews（审核台的视频）**
  ③ data/logs 里超过 3 天的日志
  ④ data/uploads 里超过 14 天的 fangpin_* / batch_* / cover_*（我们自己的中间图）

用户上传的素材（其它文件名）和登录资料一律不动。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Dict

import config


def _size(p: Path) -> int:
    try:
        return p.stat().st_size if p.is_file() else 0
    except Exception:
        return 0


def prune_picks_images(dry: bool = False) -> Dict[str, int]:
    """
    删掉 data/picks/img 里**没有被任何批次引用**的图片。

    判定：把每个批次 json 里 items[*].image / image_file 收集起来当白名单，
    其它的一律是孤儿（批次删了、图没删）。
    """
    root = config.DATA_DIR / "picks"
    img_dir = root / "img"
    if not img_dir.is_dir():
        return {"removed": 0, "bytes": 0}

    keep = set()
    for f in root.glob("*.json"):
        if f.name == "schedule.json":
            continue
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for it in (doc.get("items") or []):
            if not isinstance(it, dict):
                continue
            for k in ("image", "image_file", "image_url", "cover"):
                v = str(it.get(k) or "").strip()
                if v:
                    keep.add(v.replace("\\", "/").split("/")[-1])

    # ★ 2026-10-29 修：选品车的图也存在 data/picks/img，
    #   但批次信息在 data/pickcart.json —— 以前没进白名单，被当孤儿删掉了，
    #   用户反映「重开软件选品车的商品图就没了」。
    try:
        _pc = config.DATA_DIR / "pickcart.json"
        if _pc.is_file():
            _doc = json.loads(_pc.read_text(encoding="utf-8"))
            for _s in (_doc.get("sets") or []):
                for it in (_s.get("items") or []):
                    if not isinstance(it, dict):
                        continue
                    for k in ("image", "image_file", "image_url", "cover"):
                        v = str(it.get(k) or "").strip()
                        if v:
                            keep.add(v.replace("\\", "/").split("/")[-1])
    except Exception:
        pass

    removed = 0
    freed = 0
    for f in list(img_dir.rglob("*")):
        if not f.is_file():
            continue
        if f.name in keep:
            continue
        sz = _size(f)
        if not dry:
            try:
                f.unlink()
            except Exception:
                continue
        removed += 1
        freed += sz
    return {"removed": removed, "bytes": freed, "kept": len(keep)}


def prune_tmp(days: float = 1.0, dry: bool = False) -> Dict[str, int]:
    d = config.DATA_DIR / "tmp"
    if not d.is_dir():
        return {"removed": 0, "bytes": 0}
    deadline = time.time() - days * 86400
    removed = 0
    freed = 0
    for f in list(d.rglob("*")):
        if not f.is_file():
            continue
        try:
            if f.stat().st_mtime < deadline:
                sz = _size(f)
                if not dry:
                    f.unlink()
                removed += 1
                freed += sz
        except Exception:
            pass
    return {"removed": removed, "bytes": freed}


def prune_logs(days: float = 3.0, dry: bool = False) -> Dict[str, int]:
    d = config.DATA_DIR / "logs"
    if not d.is_dir():
        return {"removed": 0, "bytes": 0}
    deadline = time.time() - days * 86400
    removed = 0
    freed = 0
    for f in list(d.iterdir()):
        if not f.is_file():
            continue
        try:
            if f.stat().st_mtime < deadline:
                sz = _size(f)
                if not dry:
                    f.unlink()
                removed += 1
                freed += sz
        except Exception:
            pass
    return {"removed": removed, "bytes": freed}


_UPLOAD_PREFIXES = ("fangpin_", "batch_", "cover_", "prod_")


def prune_uploads(days: float = 14.0, dry: bool = False) -> Dict[str, int]:
    """
    只删**我们程序自己产生的中间图**（fangpin_ / batch_ / cover_ / prod_），
    且要超过 14 天。**你上传的素材（其它名字）一律不动。**
    """
    d = config.UPLOAD_DIR
    if not d.is_dir():
        return {"removed": 0, "bytes": 0}
    deadline = time.time() - days * 86400
    removed = 0
    freed = 0
    for f in list(d.rglob("*")):
        if not f.is_file():
            continue
        if not f.name.startswith(_UPLOAD_PREFIXES):
            continue
        try:
            if f.stat().st_mtime < deadline:
                sz = _size(f)
                if not dry:
                    f.unlink()
                removed += 1
                freed += sz
        except Exception:
            pass
    return {"removed": removed, "bytes": freed}


def run(dry: bool = False) -> Dict[str, Dict[str, int]]:
    """跑一遍全部规则，返回各条的结果。"""
    out = {
        "picks_images": prune_picks_images(dry=dry),
        "tmp": prune_tmp(dry=dry),
        "logs": prune_logs(dry=dry),
        "uploads": prune_uploads(dry=dry),
    }
    total = sum(v.get("bytes", 0) for v in out.values())
    out["total_bytes"] = {"bytes": total}
    return out


def run_quiet(log=None) -> None:
    """启动时静默跑一遍（出错不抛）。"""
    try:
        r = run()
        mb = r.get("total_bytes", {}).get("bytes", 0) / 1048576
        if mb >= 1 and log:
            log("自动清理：释放 %.1f MB（picks 孤儿图 %d 张）"
                % (mb, r["picks_images"].get("removed", 0)))
    except Exception:
        pass


if __name__ == "__main__":
    import sys

    dry = "--dry" in sys.argv
    r = run(dry=dry)
    for k, v in r.items():
        if k == "total_bytes":
            continue
        print("  %-14s 删了 %5d 个  %8.1f MB"
              % (k, v.get("removed", 0), v.get("bytes", 0) / 1048576))
    print("  合计 %.2f MB%s"
          % (r["total_bytes"]["bytes"] / 1048576,
             "（试运行，没真删）" if dry else ""))
