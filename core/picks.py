# -*- coding: utf-8 -*-
"""
选品结果存储。

把百应选品广场爬到的商品存到本地，供界面展示和定时抓取用。

为什么要存本地而不是每次现抓：
  用户要求"即使不打开软件，到点也自动抓；打开软件就能看到最新结果"——
  所以抓取和展示必须解耦：抓取（可能由 Windows 计划任务在后台跑）写文件，
  界面只管读最新的那一份。

目录结构：
  data/picks/
    20261014_0830.json      一批结果（id 就是文件名）
    img/<set_id>_0.jpg      商品图（下载到本地，避免界面加载不出来）
    schedule.json           定时设置
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional

import config
from core import jsonstore

SETS_DIR = config.DATA_DIR / "picks"
IMG_DIR = SETS_DIR / "img"
SCHEDULE_FILE = SETS_DIR / "schedule.json"

DEFAULT_SCHEDULE: Dict[str, Any] = {
    "enabled": False,
    "time": "08:30",
    "prompt": "",
    "account_id": "",
    "top": 20,
    "last_run": "",
    "last_status": "",
}

KEEP_SETS = 40          # 最多留多少批，超了删最旧的


def ensure_dirs() -> None:
    SETS_DIR.mkdir(parents=True, exist_ok=True)
    IMG_DIR.mkdir(parents=True, exist_ok=True)


def _slug(text: str, n: int = 24) -> str:
    """把提示词变成能当文件名的一小段。"""
    t = re.sub(r"[^\w\u4e00-\u9fff]+", "", (text or "").strip())
    return (t[:n] or "picks")


def new_set_id(prompt: str = "") -> str:
    return time.strftime("%Y%m%d_%H%M%S") + "_" + _slug(prompt, 12)


# --------------------------------------------------------------------------
# 一批结果
# --------------------------------------------------------------------------
def save_set(items: List[Dict[str, Any]], prompt: str = "", account: str = "",
             source: str = "manual", top: int = 0,
             set_id: str = "", sort_by: str = "sales") -> Dict[str, Any]:
    """存一批选品结果，返回这一批的完整内容。"""
    ensure_dirs()
    sid = set_id or new_set_id(prompt)
    now = time.strftime("%Y-%m-%d %H:%M:%S")

    clean: List[Dict[str, Any]] = []
    for i, it in enumerate(items or []):
        if not isinstance(it, dict):
            continue
        rec = {
            "pick_id": "%s_%d" % (sid, i),
            "title": (it.get("title") or "").strip()[:120],
            "price": float(it.get("price") or 0),
            "commission_rate": float(it.get("commission_rate") or 0),
            "commission_amount": float(it.get("commission_amount") or 0),
            "sales": (it.get("sales") or "").strip(),
            "sales_num": float(it.get("sales_num") or 0),
            "tags": list(it.get("tags") or [])[:6],
            "url": (it.get("url") or "").strip(),
            # 百应决策页链接（一键成片截图用）
            "url_pipeline": (it.get("url_pipeline") or "").strip(),
            "image": (it.get("image") or it.get("image_url") or "").strip(),
            # ★ 这两个以前**没进白名单**，被直接丢掉了 ——
            #   截图明明成功了（图 5/5），入库后却什么都没有，选品页全占位图。
            "image_url": (it.get("image_url") or it.get("image") or "").strip(),
            "image_source": (it.get("image_source") or "").strip(),
            # ---- 按教程判断出来的结论和依据（教程：一看曲线二看销量三看下单频率）----
            "pick_tag": (it.get("pick_tag") or "").strip(),
            "pick_why": (it.get("pick_why") or "").strip(),
            "pick_key": (it.get("pick_key") or "").strip(),
            "pick_score": int(it.get("pick_score") or 0),
            "pick_sales": str(it.get("pick_sales") or ""),
            "pick_sold": str(it.get("pick_sold") or ""),
            "pick_creators": str(it.get("pick_creators") or ""),
            "pick_views": str(it.get("pick_views") or ""),
            "pick_order_creators": str(it.get("pick_order_creators") or ""),
            "pick_conv": str(it.get("pick_conv") or ""),
            "pick_good": str(it.get("pick_good") or ""),
            "pick_curve": str(it.get("pick_curve") or ""),
            "pick_chart": bool(it.get("pick_chart")),
            # ★ 需求2（按抖音号选品）要溯源：商品ID / 来源号 / 作品链接
            "product_id": str(it.get("product_id") or "").strip(),
            "from_douyin": (it.get("from_douyin") or "").strip(),
            "work_url": (it.get("work_url") or "").strip(),
            "source_kind": (it.get("source_kind") or "").strip(),
            "raw": (it.get("raw") or "")[:300],
        }
        clean.append(rec)

    doc = {
        "id": sid,
        "prompt": (prompt or "").strip(),
        "account": (account or "").strip(),
        "source": source,                 # auto=定时抓的 / manual=手动抓的
        "sort_by": (sort_by or "").strip() or "none",   # sales/commission/price/none
        "top": int(top or len(clean)),
        "count": len(clean),
        "created_at": now,
        "created_ts": time.time(),
        "items": clean,
    }
    jsonstore.write_json(SETS_DIR / ("%s.json" % sid), doc)
    prune()
    return doc


def get(set_id: str) -> Optional[Dict[str, Any]]:
    if not set_id:
        return None
    sid = re.sub(r"[^\w\-]", "", set_id)
    if not sid:
        return None
    path = SETS_DIR / ("%s.json" % sid)
    if not path.is_file():
        return None
    return jsonstore.read_json(path)


def latest(prompt: str = "") -> Optional[Dict[str, Any]]:
    """
    取最新的一批。

    给了 prompt 就优先找**最近一次用同样提示词抓的**（用户可能给不同品类设了不同定时），
    找不到就退回全局最新。
    """
    sets = list_sets(limit=KEEP_SETS)
    if not sets:
        return None
    if prompt:
        want = (prompt or "").strip()
        for s in sets:
            if (s.get("prompt") or "").strip() == want:
                return get(s["id"])
    return get(sets[0]["id"])


def delete_set(set_id: str) -> Dict[str, Any]:
    """
    删掉某一批选品（用户要求：已完成的选品要能删）。

    和 get()/prune() 用同一套定位方式：`SETS_DIR/<清洗过的id>.json`。
    只删**这一批的 json 和它的商品图**，不碰别的批次、不碰账号和素材。

    返回 {ok, error, message, deleted, images_removed}
    """
    sid = re.sub(r"[^\w\-]", "", (set_id or "").strip())
    if not sid:
        return {"ok": False, "error": "没说要删哪一批", "deleted": 0}

    path = SETS_DIR / ("%s.json" % sid)
    if not path.is_file():
        return {"ok": False, "error": "找不到这一批：%s" % (set_id or ""), "deleted": 0}

    # 先把这批的商品和标题读出来，好把图片也清掉、好报数
    count = 0
    title = sid
    names = []
    try:
        doc = jsonstore.read_json(path, default={}) or {}
        items = doc.get("items") or []
        count = len(items)
        title = (doc.get("prompt") or sid).strip() or sid
        for it in items:
            nm = (it.get("image_url") or it.get("image_file") or "").strip()
            # 只删"本目录下的文件名"，带路径的一律跳过（防误删）
            if nm and "/" not in nm and "\\" not in nm and ".." not in nm:
                names.append(nm)
    except Exception:
        pass

    try:
        path.unlink()
    except Exception as exc:
        return {"ok": False, "error": "删不掉：%s" % exc, "deleted": 0}

    # 顺手把这批的商品图删掉（省地方）
    gone = 0
    for nm in names:
        try:
            f = IMG_DIR / nm
            if f.is_file():
                f.unlink()
                gone += 1
        except Exception:
            pass

    return {
        "ok": True, "deleted": count, "images_removed": gone, "id": sid,
        "message": "已删除「%s」（%d 个商品%s）"
                   % (title, count, "，%d 张图" % gone if gone else ""),
    }


def list_sets(limit: int = 30) -> List[Dict[str, Any]]:
    """按时间倒序列出所有批次（只读摘要，不读 items）。"""
    ensure_dirs()
    out: List[Dict[str, Any]] = []
    for f in SETS_DIR.glob("*.json"):
        if f.name == SCHEDULE_FILE.name:
            continue
        try:
            doc = jsonstore.read_json(f)
        except Exception:
            continue
        if not isinstance(doc, dict) or "id" not in doc:
            continue
        out.append({
            "id": doc.get("id", ""),
            "prompt": doc.get("prompt", ""),
            "account": doc.get("account", ""),
            "source": doc.get("source", ""),
            "count": doc.get("count", len(doc.get("items") or [])),
            "sort_by": doc.get("sort_by", ""),
            "created_at": doc.get("created_at", ""),
            "created_ts": doc.get("created_ts", 0),
        })
    out.sort(key=lambda x: x.get("created_ts") or 0, reverse=True)
    return out[:limit]


def prune(keep: int = KEEP_SETS) -> int:
    """只留最近 keep 批，其余连同图片一起删掉。"""
    sets = list_sets(limit=9999)
    removed = 0
    for s in sets[keep:]:
        sid = s.get("id")
        try:
            (SETS_DIR / ("%s.json" % sid)).unlink(missing_ok=True)
            for img in IMG_DIR.glob("%s_*" % sid):
                img.unlink(missing_ok=True)
            removed += 1
        except Exception:
            continue
    return removed


# --------------------------------------------------------------------------
# 定时设置
# --------------------------------------------------------------------------
def schedule() -> Dict[str, Any]:
    ensure_dirs()
    if not SCHEDULE_FILE.is_file():
        return dict(DEFAULT_SCHEDULE)
    try:
        doc = jsonstore.read_json(SCHEDULE_FILE)
    except Exception:
        return dict(DEFAULT_SCHEDULE)
    out = dict(DEFAULT_SCHEDULE)
    if isinstance(doc, dict):
        out.update({k: doc[k] for k in DEFAULT_SCHEDULE if k in doc})
    return out


def set_schedule(**kw: Any) -> Dict[str, Any]:
    ensure_dirs()
    cur = schedule()
    for k, v in (kw or {}).items():
        if k in DEFAULT_SCHEDULE and v is not None:
            cur[k] = v
    if "time" in kw and kw["time"]:
        m = re.match(r"^\s*(\d{1,2})\s*[:：]\s*(\d{1,2})\s*$", str(kw["time"]))
        if m:
            cur["time"] = "%02d:%02d" % (min(23, int(m.group(1))), min(59, int(m.group(2))))
    if "top" in kw:
        try:
            cur["top"] = max(1, min(100, int(kw["top"])))
        except Exception:
            cur["top"] = 20
    jsonstore.write_json(SCHEDULE_FILE, cur)
    return cur


def mark_run(status: str) -> Dict[str, Any]:
    return set_schedule(last_run=time.strftime("%Y-%m-%d %H:%M:%S"), last_status=status)


# --------------------------------------------------------------------------
# 找商品
# --------------------------------------------------------------------------
def find_item(pick_id: str) -> Optional[Dict[str, Any]]:
    """按 pick_id 找出商品（顺便带上它属于哪一批）。"""
    if not pick_id or "_" not in pick_id:
        return None
    sid = pick_id.rsplit("_", 1)[0]
    doc = get(sid)
    if not doc:
        return None
    for it in doc.get("items") or []:
        if it.get("pick_id") == pick_id:
            out = dict(it)
            out["_set"] = {"id": doc.get("id"), "prompt": doc.get("prompt"),
                           "account": doc.get("account")}
            return out
    return None
