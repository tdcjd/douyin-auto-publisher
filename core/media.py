# -*- coding: utf-8 -*-
"""
素材库管理。

两处素材：
  data/uploads  —— 用户上传的 + 从百应选品抓回来的商品图（source="upload"）
  data/gen      —— AI 生成视频的产物（source="gen"）

设计原则跟删账号一致：**删除是移到 data/trash/media/，不是真删**，
万一删错了还能捞回来（TRASH_KEEP_DAYS 天）。
"""

from __future__ import annotations

import json
import shutil
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Any, Dict, List, Optional

import config

SOURCE_UPLOAD = "upload"
SOURCE_GEN = "gen"
SOURCE_ALL = "all"
SOURCES = {SOURCE_UPLOAD, SOURCE_GEN, SOURCE_ALL}

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
TEXT_EXTS = {".txt", ".md"}


class MediaError(Exception):
    """可以直接展示给用户的错误。"""


def dir_of(source: str) -> Optional[Path]:
    if source == SOURCE_UPLOAD:
        return config.UPLOAD_DIR
    if source == SOURCE_GEN:
        return config.GEN_DIR
    return None


def _dirs(source: str) -> List[Path]:
    if source == SOURCE_ALL:
        return [config.UPLOAD_DIR, config.GEN_DIR]
    d = dir_of(source)
    if d is None:
        raise MediaError("source 只能是 upload / gen / all，收到：%s" % source)
    return [d]


def _which_source(path: Path) -> str:
    try:
        if config.UPLOAD_DIR.resolve() in path.resolve().parents:
            return SOURCE_UPLOAD
        if config.GEN_DIR.resolve() in path.resolve().parents:
            return SOURCE_GEN
    except Exception:
        pass
    return ""


def item_of(path: Path) -> Dict[str, Any]:
    """把一个素材文件描述成前端/智能体都能用的结构。"""
    try:
        st = path.stat()
    except OSError:
        return {}
    kind = config.kind_of_ext(path.suffix)
    out = {
        "name": path.name,
        "source": _which_source(path),
        "kind": kind,
        "ext": path.suffix.lower(),
        "size": st.st_size,
        "size_text": _human(st.st_size),
        "mtime": st.st_mtime,
        "time_text": time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime)),
    }
    try:
        out["rel_path"] = str(path.relative_to(config.ROOT)).replace("\\", "/")
        out["path"] = str(path)
    except Exception:
        out["rel_path"] = path.name
        out["path"] = str(path)
    if path.suffix.lower() in IMAGE_EXTS:
        try:
            from core import imgutil

            wh = imgutil.image_size(path)
            if wh:
                out["width"], out["height"] = wh
                out["dimension"] = "%d×%d" % wh
                out["big_enough"] = min(wh) >= imgutil.MIN_SIDE
        except Exception:
            pass
    return out


def _human(n: int) -> str:
    if n < 1024:
        return "%d B" % n
    if n < 1048576:
        return "%.1f KB" % (n / 1024)
    if n < 1073741824:
        return "%.1f MB" % (n / 1048576)
    return "%.2f GB" % (n / 1073741824)


def list_media(
    kind: str = "",
    source: str = SOURCE_UPLOAD,
    limit: int = 200,
    order: str = "time",
) -> List[Dict[str, Any]]:
    config.ensure_dirs()
    items: List[Dict[str, Any]] = []
    for d in _dirs(source):
        if not d.is_dir():
            continue
        for p in d.iterdir():
            if not p.is_file() or p.name.startswith("__"):
                continue
            if kind and config.kind_of_ext(p.suffix) != kind:
                continue
            it = item_of(p)
            if it:
                items.append(it)
    if order == "name":
        items.sort(key=lambda x: x["name"])
    elif order == "size":
        items.sort(key=lambda x: -x["size"])
    else:
        items.sort(key=lambda x: -x["mtime"])
    return items[:limit]


def find_media(name: str, source: str = SOURCE_ALL) -> Optional[Path]:
    """按文件名（或相对路径）找素材。"""
    raw = (name or "").strip().replace("\\", "/")
    if not raw:
        return None
    # 允许传 data/uploads/xxx.mp4 这种相对路径
    if "/" in raw:
        cand = (config.ROOT / raw).resolve()
        if cand.is_file():
            return cand
    base = Path(raw).name
    for d in _dirs(source):
        cand = d / base
        if cand.is_file():
            return cand
    return None


def _trash(source: str) -> Path:
    d = config.TRASH_DIR / "media" / (source or SOURCE_UPLOAD)
    d.mkdir(parents=True, exist_ok=True)
    return d


def delete_media(names: List[str], source: str = SOURCE_ALL) -> Dict[str, Any]:
    """把指定的素材移进回收站。返回删除详情。"""
    if not names:
        raise MediaError("没有指定要删的文件")
    deleted, missing = [], []
    for raw in names:
        p = find_media(str(raw), source)
        if p is None:
            missing.append(str(raw))
            continue
        src = _which_source(p) or SOURCE_UPLOAD
        target = _trash(src) / ("%d_%s" % (int(time.time()), p.name))
        try:
            shutil.move(str(p), str(target))
            deleted.append({"name": p.name, "source": src})
        except Exception as exc:
            missing.append("%s（%s）" % (p.name, exc))
    return {"deleted": deleted, "missing": missing, "count": len(deleted)}


def clear_media(kind: str = "", source: str = SOURCE_UPLOAD) -> Dict[str, Any]:
    """清空某类素材（同样进回收站）。"""
    items = list_media(kind=kind, source=source, limit=10000)
    return delete_media([i["name"] for i in items], source=source)


def rename_media(old: str, new: str, source: str = SOURCE_ALL) -> Dict[str, Any]:
    p = find_media(old, source)
    if p is None:
        raise MediaError("找不到文件：%s" % old)
    new_name = Path((new or "").strip()).name
    if not new_name:
        raise MediaError("新文件名不能为空")
    if not Path(new_name).suffix:
        new_name += p.suffix
    target = p.with_name(new_name)
    if target.exists():
        raise MediaError("已经有同名文件了：%s" % new_name)
    p.rename(target)
    return item_of(target)


def import_from_url(
    url: str,
    source: str = SOURCE_UPLOAD,
    name: str = "",
) -> Dict[str, Any]:
    """把一个公网地址的图片/视频/文本抓进素材库（智能体「添加素材」用）。"""
    url = (url or "").strip()
    if not url.startswith("http"):
        raise MediaError("素材地址必须以 http 开头")
    config.ensure_dirs()

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = resp.read(80 * 1024 * 1024)
    except Exception as exc:
        raise MediaError("下载失败：%s" % exc)

    if not body:
        raise MediaError("下载下来是空的")

    ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
    if ext not in IMAGE_EXTS | VIDEO_EXTS | TEXT_EXTS:
        ext = ".jpg"
    if name:
        base = Path(name).name
        if not Path(base).suffix:
            base += ext
    else:
        base = "%s_import_%s%s" % (time.strftime("%Y%m%d_%H%M%S"), uuid.uuid4().hex[:6], ext)

    target_dir = dir_of(source) or config.UPLOAD_DIR
    target = target_dir / base
    target.write_bytes(body)
    return item_of(target)

# --------------------------------------------------------------------------
# 文件类型嗅探：豆包那边下载下来的文件名可能是 .exe / .bin 之类的怪扩展名，
# 不能信扩展名，要看文件头。
# --------------------------------------------------------------------------
def sniff_kind_bytes(head: bytes) -> tuple:
    """只看前若干字节判断类型（豆包取片时字节在内存里，没有文件）。"""
    head = head or b""
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return ("video", ".mov" if head[8:11] == b"qt " else ".mp4")
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return ("video", ".webm")
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ("image", ".webp")
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return ("image", ".png")
    if head[:2] == b"\xff\xd8":
        return ("image", ".jpg")
    if head[:3] == b"GIF":
        return ("image", ".gif")
    if head[:2] == b"BM":
        return ("image", ".bmp")
    return ("", "")


def sniff_kind(path) -> tuple:
    """返回 (kind, ext)。读文件头判断真实类型，判断不出来就按扩展名。"""
    p = Path(path)
    try:
        head = p.read_bytes()[:16]
    except Exception:
        head = b""

    kind, ext0 = sniff_kind_bytes(head)
    if kind:
        return (kind, ext0)

    ext = p.suffix.lower()
    if ext in VIDEO_EXTS:
        return ("video", ext)
    if ext in IMAGE_EXTS:
        return ("image", ext)
    if ext in TEXT_EXTS:
        return ("text", ext)
    return ("", ext)


# 常见下载目录：豆包网页版点「下载」时，文件可能落到这些地方
def download_dirs() -> List[Path]:
    home = Path.home()
    out = []
    for d in (home / "Downloads", home / "Desktop", home / "Documents"):
        if d.is_dir():
            out.append(d)
    out.append(config.UPLOAD_DIR)
    return out


def import_local(path, source: str = SOURCE_UPLOAD, name: str = "") -> Dict[str, Any]:
    """把一个本地文件（不管扩展名多怪）收进素材库，按真实类型改名。"""
    src = Path(path)
    if not src.is_file():
        raise MediaError("文件不存在：%s" % path)
    kind, ext = sniff_kind(src)
    if kind not in ("video", "image"):
        raise MediaError("这个文件看起来不是视频也不是图片（%s）" % src.name)
    config.ensure_dirs()
    base = Path(name).name if name else src.name
    if not base.lower().endswith(ext):
        base = Path(base).stem + ext
    target_dir = dir_of(source) or config.UPLOAD_DIR
    target = target_dir / base
    if target.exists():
        target = target_dir / ("%s_%s%s" % (Path(base).stem, uuid.uuid4().hex[:6], ext))
    try:
        shutil.copy2(src, target)
    except Exception as exc:
        raise MediaError("复制失败：%s" % exc)
    return item_of(target)


def scan_downloads(hours: int = 24, kinds=("video", "image"), limit: int = 10) -> List[Dict[str, Any]]:
    """
    扫描常见下载目录，把最近下载下来的视频/图片收进素材库。

    用途：豆包网页版点「下载」后文件会落到下载目录，程序可以直接找回来入库，
    不用用户手动去翻。
    """
    import time as _t

    cutoff = _t.time() - hours * 3600
    found: List[Dict[str, Any]] = []
    seen = set()
    for d in download_dirs():
        try:
            files = [f for f in d.iterdir() if f.is_file()]
        except Exception:
            continue
        files.sort(key=lambda f: -f.stat().st_mtime)
        for f in files[:60]:
            try:
                if f.stat().st_mtime < cutoff:
                    continue
                if f.name.startswith("~$") or f.name.startswith("."):
                    continue
                kind, ext = sniff_kind(f)
                if kind not in kinds:
                    continue
                key = (f.name, f.stat().st_size)
                if key in seen:
                    continue
                seen.add(key)
                # 已经在素材库里的跳过
                try:
                    if f.parent.resolve() == config.UPLOAD_DIR.resolve():
                        continue
                except Exception:
                    pass
                found.append({"path": str(f), "name": f.name, "kind": kind, "size": f.stat().st_size})
            except Exception:
                continue
            if len(found) >= limit:
                break
        if len(found) >= limit:
            break
    return found

# --------------------------------------------------------------------------
# 标签 / 分组 / 搜索 / 批量
# --------------------------------------------------------------------------
# 标签存在 data/media_tags.json：{ "文件名": {"tags": [...], "group": "...", "note": "..."} }
# 用文件名做键（不随内容变），删了文件标签也跟着清掉。

def _tags_path() -> Path:
    config.ensure_dirs()
    return config.DATA_DIR / "media_tags.json"


def _load_tags() -> Dict[str, Any]:
    f = _tags_path()
    if not f.is_file():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_tags(data: Dict[str, Any]) -> None:
    from core import jsonstore

    jsonstore.write_json(_tags_path(), data)


def all_tags() -> List[Dict[str, Any]]:
    """所有用过的标签 + 每个标签下有几个素材（界面做筛选按钮用）。"""
    counter: Dict[str, int] = {}
    groups: Dict[str, int] = {}
    for meta in _load_tags().values():
        for t in (meta.get("tags") or []):
            counter[t] = counter.get(t, 0) + 1
        g = (meta.get("group") or "").strip()
        if g:
            groups[g] = groups.get(g, 0) + 1
    return [
        {"tags": sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])),
         "groups": sorted(groups.items(), key=lambda kv: (-kv[1], kv[0]))},
    ][0]


def set_tags(name: str, tags: Optional[List[str]] = None,
             group: Optional[str] = None, note: Optional[str] = None) -> Dict[str, Any]:
    """给某个素材设置标签 / 分组 / 备注。"""
    data = _load_tags()
    key = str(name)
    meta = data.get(key) or {}
    if tags is not None:
        clean = []
        for t in tags:
            t = str(t).strip()
            if t and t not in clean:
                clean.append(t)
        meta["tags"] = clean[:12]
    if group is not None:
        meta["group"] = str(group).strip()[:40]
    if note is not None:
        meta["note"] = str(note).strip()[:200]
    meta["updated_at"] = time.time()
    data[key] = meta
    _save_tags(data)
    return meta


def get_meta(name: str) -> Dict[str, Any]:
    return _load_tags().get(str(name)) or {}


def search_media(keyword: str = "", tags: Optional[List[str]] = None,
                 group: str = "", kind: str = "", source: str = SOURCE_ALL,
                 sort: str = "new") -> List[Dict[str, Any]]:
    """
    搜索 / 筛选素材。

    keyword: 匹配文件名或备注
    tags:    必须同时包含这些标签（AND）
    group:   分组名
    kind:    video / image / text
    sort:    new=最新在前 / old=最旧在前 / size=按体积 / name=按名称
    """
    items = list_media(source)
    want_tags = [str(t) for t in (tags or []) if str(t).strip()]
    kw = (keyword or "").strip().lower()

    out = []
    for it in items:
        meta = get_meta(it.get("name") or "")
        it["tags"] = meta.get("tags") or []
        it["group"] = meta.get("group") or ""
        it["note"] = meta.get("note") or ""
        if kind and it.get("kind") != kind:
            continue
        if group and (it.get("group") or "") != group:
            continue
        if want_tags and not all(t in it["tags"] for t in want_tags):
            continue
        if kw:
            hay = " ".join([str(it.get("name") or ""), str(it.get("note") or ""),
                            " ".join(it["tags"]), str(it.get("group") or "")]).lower()
            if kw not in hay:
                continue
        out.append(it)

    if sort == "old":
        out.sort(key=lambda x: x.get("mtime") or 0)
    elif sort == "size":
        out.sort(key=lambda x: x.get("size") or 0, reverse=True)
    elif sort == "name":
        out.sort(key=lambda x: str(x.get("name") or ""))
    else:
        out.sort(key=lambda x: x.get("mtime") or 0, reverse=True)
    return out


def batch(names: Sequence[str], action: str = "delete",
          tags: Optional[List[str]] = None, group: str = "") -> Dict[str, Any]:
    """
    批量操作。

    action: delete=删除 / add_tags=加标签 / remove_tags=去标签 / set_group=设分组
    """
    done, failed = 0, []
    for n in (names or []):
        try:
            if action == "delete":
                if delete_media(n):
                    done += 1
                    data = _load_tags()
                    if n in data:
                        data.pop(n, None)
                        _save_tags(data)
                else:
                    failed.append(n)
            elif action == "add_tags":
                meta = get_meta(n)
                cur = list(meta.get("tags") or [])
                for t in (tags or []):
                    if t not in cur:
                        cur.append(t)
                set_tags(n, tags=cur)
                done += 1
            elif action == "remove_tags":
                meta = get_meta(n)
                cur = [t for t in (meta.get("tags") or []) if t not in (tags or [])]
                set_tags(n, tags=cur)
                done += 1
            elif action == "set_group":
                set_tags(n, group=group)
                done += 1
            else:
                failed.append("%s(未知操作)" % n)
        except Exception as exc:
            failed.append("%s(%s)" % (n, exc))
    return {"ok": True, "done": done, "failed": failed,
            "total": len(names or []), "action": action}

