# -*- coding: utf-8 -*-
"""重新打包两个压缩包（自动发布.zip / 自动发布-公开版.zip），内容用当前最新代码。

· 自动发布.zip        ：源码 + dist 里打包好的 exe + data/bin/ffmpeg.exe（给新电脑直接跑）
· 自动发布-公开版.zip  ：只有源码（不含 exe、不含 ffmpeg、不含任何数据）

都**不含**用户数据：data/profiles、data/uploads、data/accounts.json、日志、备份等。
"""
from __future__ import annotations

import os
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOP = "自动发布"                     # 压缩包里的顶层目录名

FULL_ZIP = ROOT / "自动发布.zip"
PUB_ZIP = ROOT / "自动发布-公开版.zip"

# ---- 永远不打包的东西 ----
EXCLUDE_DIRS = {
    ".venv", ".git", "__pycache__", "_data_backups", "dist_old", "build",
    "node_modules", ".pytest_cache", ".idea", ".mypy_cache",
    "data/profiles", "data/uploads", "data/tmp", "data/logs", "data/picks", "mini_qc/data",
    "data/pins", "data/qc", "data/users",
}
# data 下**只允许**这几个文件进完整包
DATA_ALLOW = {"data/.gitkeep", "data/bin/ffmpeg.exe"}

# ---- 源码白名单（相对路径前缀）----
SRC_DIRS = ("core/", "static/", "extras/", "tools/", ".vscode/",
            "mini_qc/")
SRC_ROOT_EXT = (".py", ".bat", ".txt", ".md", ".spec", ".gitignore",
                ".cfg", ".toml", ".json")


def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


def _excluded(rel: str) -> bool:
    for d in EXCLUDE_DIRS:
        if rel == d or rel.startswith(d + "/"):
            return True
    low = rel.lower()
    if "/__pycache__/" in "/" + low:
        return True
    if low.endswith((".pyc", ".pyo", ".log", ".tmp", ".bak")):
        return True
    return False


def _src_files() -> list:
    out = []
    for p in ROOT.iterdir():
        if p.is_file():
            rel = _rel(p)
            if p.suffix.lower() in SRC_ROOT_EXT or p.name == ".gitignore":
                if not _excluded(rel):
                    out.append(p)
    for d in SRC_DIRS:
        base = ROOT / d
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if not p.is_file():
                continue
            rel = _rel(p)
            if _excluded(rel):
                continue
            if d == "tools/" and p.suffix.lower() != ".py":
                continue
            if d == ".vscode/" and p.suffix.lower() not in (".json",):
                continue
            out.append(p)
    return sorted(out, key=lambda x: _rel(x))


def _dist_files() -> list:
    base = ROOT / "dist" / "DouyinPublisher"
    if not base.is_dir():
        return []
    out = []
    for p in base.rglob("*"):
        if not p.is_file():
            continue
        rel = _rel(p)
        if _excluded(rel):
            continue
        # 不把运行数据/日志打进包
        if "/data/" in "/" + rel:
            continue
        out.append(p)
    return sorted(out, key=lambda x: _rel(x))


def build(zip_path: Path, files: list) -> None:
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=6) as z:
        for p in files:
            z.write(p, "%s/%s" % (TOP, _rel(p)))
    print("  %s：%d 个文件，%.1f MB"
          % (zip_path.name, len(files), zip_path.stat().st_size / 1048576))


def main() -> None:
    src = _src_files()
    print("  源码文件：%d 个" % len(src))
    build(PUB_ZIP, src)

    extra = []
    ff = ROOT / "data" / "bin" / "ffmpeg.exe"
    if ff.is_file():
        extra.append(ff)
        print("  带上 ffmpeg：%s（%.1f MB）" % (ff.name, ff.stat().st_size / 1048576))
    dist = _dist_files()
    print("  dist 文件：%d 个" % len(dist))
    build(FULL_ZIP, src + extra + dist)


if __name__ == "__main__":
    main()
