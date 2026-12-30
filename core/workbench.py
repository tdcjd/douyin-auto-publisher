# -*- coding: utf-8 -*-
"""工作台：全局固定预设 + 发布账号引用 + 选品池子选择。

用户需求（2026-11-17）
--------------------------------------------------------------------------
· 顶部「千川投放」后面加一个「工作台」
· 左边是按发布账号排的头像 + 昵称，点谁右边就是谁的独立工作页
· 右边从上到下：选品区、固定预设卡片、审核台
· 预设是**全局**的，账号**引用**它（一个账号可以引用多个）
· 预设卡片的内容直接复用「选品车分组卡片」的数据结构（不另建一套）
· 选品从预设里挪出来：池子公用，两种抓法（自动抓取 / 选品车抓取）
· 豆包号 / 抖音号**随机分配**，不手选；不够就直接拦下

存哪里
--------------------------------------------------------------------------
data/workbench.json

{
  "presets": [ {...} ],
  "refs":    { "<发布号id>": ["wp_xxx", ...] },
  "sel":     { "<发布号id>": {"pool": "cart_...", "checked": ["商品id", ...]} },
  "settings": {...}
}

池子（商品）本身不在这里 —— 直接复用选品车的批次数据
（data/pickcart.json），只是多了 meta（来源/关键词/价格/销量）。
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional

import config
from core import jsonstore

FILE = config.DATA_DIR / "workbench.json"
# 百应号风控冷却（搜索接口 11001 之后，短时间内别再拿它试）
COOLDOWN_FILE = config.DATA_DIR / "workbench_cooldown.json"
COOLDOWN_SECONDS = 600

DEFAULT_SETTINGS: Dict[str, Any] = {
    # 全局公用的大百应号（选品车抓取 / 额外截图用）
    "buyin_account_id": "",
    # 开始工作时：True=把这个账号引用的预设全部跑，False=只跑选中的
    "run_all_presets": True,
    # 商品勾选的粒度：global=全局一份；account=每个账号各一份
    "selection_scope": "global",
    # 工作台任务的并发上限：0 = 不额外限制（沿用全局浏览器闸）
    "max_concurrent": 0,
}

# 预设里 group 允许/期望的键（和 pickcart.js 的 newGroup 对齐；多出来的也保留）
GROUP_DEFAULTS: Dict[str, Any] = {
    "count": 2,
    "prompt": "",
    "tags": "",
    "opt_on": True,
    "opt_link": "",
    "douyin_web": "",
    "video_seconds": "",
    "use_dur": True,
    "opt_target_seconds": "8",
    "extra_shots": False,
    "extra_all_images": False,
    "tts_text": "",
    "keep_prev_audio": False,
    "video_generate_first": False,
    "wm_crop": False,
    # ★ 2026-11-17 用户要求：AI 自主声明默认**不勾选**
    "declare_ai": False,
    "cart": True,          # 工作台：这个预设要不要带购物车
    "face_image": "", "face_name": "",
    "bg_image": "", "bg_name": "",
    "template_video": "", "template_name": "",
    "template_hole": "", "template_dur_mode": "video",
    "cart_short_title": "",
}


# ------------------------------------------------------------------ 基础读写
def _blank() -> Dict[str, Any]:
    return {"presets": [], "refs": {}, "sel": {}, "settings": dict(DEFAULT_SETTINGS)}


def _read() -> Dict[str, Any]:
    try:
        doc = jsonstore.read_json(FILE, default=None) or {}
    except Exception:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    out = _blank()
    if isinstance(doc.get("presets"), list):
        out["presets"] = [x for x in doc["presets"] if isinstance(x, dict)]
    if isinstance(doc.get("refs"), dict):
        out["refs"] = {str(k): [str(i) for i in (v or [])]
                       for k, v in doc["refs"].items() if isinstance(v, list)}
    if isinstance(doc.get("sel"), dict):
        out["sel"] = {str(k): v for k, v in doc["sel"].items()
                      if isinstance(v, dict)}
    if isinstance(doc.get("settings"), dict):
        out["settings"].update({k: v for k, v in doc["settings"].items()
                                if k in DEFAULT_SETTINGS})
    return out


def _write(doc: Dict[str, Any]) -> None:
    try:
        jsonstore.write_json(FILE, doc, backup=True)
    except Exception:
        pass


def save(doc: Dict[str, Any]) -> Dict[str, Any]:
    """整体保存（范围小，直接写；写前补齐默认结构）。"""
    base = _blank()
    base.update(doc or {})
    _write(base)
    return base


# ------------------------------------------------------------------ 设置
def settings() -> Dict[str, Any]:
    return dict(_read().get("settings") or DEFAULT_SETTINGS)


def save_settings(kw: Dict[str, Any]) -> Dict[str, Any]:
    def _mut(cur):
        cur = cur if isinstance(cur, dict) else _blank()
        st = cur.setdefault("settings", {})
        st.update({k: v for k, v in (kw or {}).items() if k in DEFAULT_SETTINGS})
        return cur
    try:
        jsonstore.update_json(FILE, _mut, _blank())
    except Exception:
        pass
    return settings()


# ------------------------------------------------------------------ 预设
def list_presets() -> List[Dict[str, Any]]:
    return list(_read().get("presets") or [])


def get_preset(pid: str) -> Optional[Dict[str, Any]]:
    for p in list_presets():
        if str(p.get("id")) == str(pid):
            return p
    return None


def _clean_group(g: Any) -> Dict[str, Any]:
    out = dict(GROUP_DEFAULTS)
    if isinstance(g, dict):
        for k, v in g.items():
            if k in ("doubao", "publish", "uid", "brief"):
                continue          # 豆包号/发布号改成运行时随机分配
            out[k] = v
    return out


def save_preset(data: Dict[str, Any]) -> Dict[str, Any]:
    """新建或更新一个预设。data 里没有 id 就是新建。"""
    data = data or {}
    pid = str(data.get("id") or "").strip()
    name = str(data.get("name") or "").strip()[:40]
    if not name:
        raise ValueError("预设名称不能为空")
    rec = {
        "name": name,
        "target_douyin": str(data.get("target_douyin") or "").strip(),
        "caption_lib": str(data.get("caption_lib") or "").strip(),
        "tag_lib": str(data.get("tag_lib") or "").strip(),
        "group": _clean_group(data.get("group")),
        "updated_at": time.time(),
    }
    created = False

    def _mut(cur):
        nonlocal created
        cur = cur if isinstance(cur, dict) else _blank()
        presets = cur.setdefault("presets", [])
        if pid:
            for i, p in enumerate(presets):
                if str(p.get("id")) == pid:
                    rec["id"] = pid
                    rec["created_at"] = p.get("created_at") or time.time()
                    presets[i] = rec
                    return cur
        created = True
        rec["id"] = "wp_" + time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:4]
        rec["created_at"] = time.time()
        presets.insert(0, rec)
        return cur

    jsonstore.update_json(FILE, _mut, _blank())
    rec["_created"] = created
    return rec


def duplicate_preset(pid: str, name: str = "",
                     account_id: str = "") -> Dict[str, Any]:
    """复制一个全局预设（做变体用）。可顺手引用到某个账号。"""
    import copy as _copy

    p = get_preset(pid)
    if not p:
        raise ValueError("预设不存在")
    base = str(p.get("name") or "预设")[:30]
    rec = save_preset({
        "name": (name or (base + " 副本"))[:40],
        "target_douyin": p.get("target_douyin") or "",
        "caption_lib": p.get("caption_lib") or "",
        "tag_lib": p.get("tag_lib") or "",
        "group": _copy.deepcopy(p.get("group") or {}),
    })
    if account_id:
        try:
            add_ref(account_id, rec.get("id"))
        except Exception:
            pass
    return rec


def ref_counts() -> Dict[str, int]:
    """每个预设被多少个账号引用（界面显示用）。"""
    out: Dict[str, int] = {}
    for _acc, pids in refs().items():
        for pid in (pids or []):
            out[str(pid)] = int(out.get(str(pid)) or 0) + 1
    return out


def delete_preset(pid: str) -> bool:
    """彻底删除一个全局预设（同时清掉所有账号对它的引用）。"""
    pid = str(pid or "")
    if not pid:
        return False

    def _mut(cur):
        cur = cur if isinstance(cur, dict) else _blank()
        cur["presets"] = [p for p in (cur.get("presets") or [])
                          if str(p.get("id")) != pid]
        refs = cur.setdefault("refs", {})
        for acc in list(refs.keys()):
            refs[acc] = [x for x in (refs[acc] or []) if str(x) != pid]
        return cur

    jsonstore.update_json(FILE, _mut, _blank())
    return get_preset(pid) is None


# ------------------------------------------------------------------ 账号引用
def refs() -> Dict[str, List[str]]:
    return dict(_read().get("refs") or {})


def refs_of(account_id: str) -> List[str]:
    return list(refs().get(str(account_id), []))


def presets_of(account_id: str) -> List[Dict[str, Any]]:
    """这个账号引用的预设（按引用顺序，去掉已删除的）。"""
    allp = {str(p.get("id")): p for p in list_presets()}
    out = []
    for pid in refs_of(account_id):
        if pid in allp:
            out.append(allp[pid])
    return out


def set_refs(account_id: str, pids: List[str]) -> List[str]:
    account_id = str(account_id or "").strip()
    if not account_id:
        return []
    valid = {str(p.get("id")) for p in list_presets()}
    clean: List[str] = []
    for pid in (pids or []):
        pid = str(pid)
        if pid in valid and pid not in clean:
            clean.append(pid)

    def _mut(cur):
        cur = cur if isinstance(cur, dict) else _blank()
        cur.setdefault("refs", {})[account_id] = clean
        return cur

    jsonstore.update_json(FILE, _mut, _blank())
    return clean


def add_ref(account_id: str, pid: str) -> List[str]:
    cur = refs_of(account_id)
    if str(pid) not in cur:
        cur.append(str(pid))
    return set_refs(account_id, cur)


def remove_ref(account_id: str, pid: str) -> List[str]:
    return set_refs(account_id, [x for x in refs_of(account_id)
                                 if str(x) != str(pid)])


# ------------------------------------------------------------------ 选品选择
def sel_all() -> Dict[str, Any]:
    return dict(_read().get("sel") or {})


def sel_of(account_id: str) -> Dict[str, Any]:
    v = sel_all().get(str(account_id)) or {}
    return {"pool": str(v.get("pool") or ""),
            "checked": [str(x) for x in (v.get("checked") or [])]}


def set_sel(account_id: str, pool: Optional[str] = None,
            checked: Optional[List[str]] = None) -> Dict[str, Any]:
    """保存某个账号的"当前池子 + 勾选商品"。

    pool 传 None 表示不改；checked 传 None 表示不改。
    """
    account_id = str(account_id or "").strip()
    if not account_id:
        raise ValueError("缺少发布账号")

    def _mut(cur):
        cur = cur if isinstance(cur, dict) else _blank()
        sel = cur.setdefault("sel", {})
        one = sel.get(account_id) or {}
        if pool is not None:
            one["pool"] = str(pool)
            # 换池子时，勾选默认清空（商品 ID 不一样，留着会出错）
            if str(pool) != str((sel.get(account_id) or {}).get("pool") or ""):
                one["checked"] = []
        if checked is not None:
            one["checked"] = [str(x) for x in checked]
        sel[account_id] = one
        return cur

    jsonstore.update_json(FILE, _mut, _blank())
    return sel_of(account_id)


def set_global_checked(checked: List[str]) -> List[str]:
    """全局勾选：存在 settings 旁边的一个虚拟账号键里（__global__）。"""
    def _mut(cur):
        cur = cur if isinstance(cur, dict) else _blank()
        sel = cur.setdefault("sel", {})
        one = sel.get("__global__") or {}
        one["checked"] = [str(x) for x in (checked or [])]
        sel["__global__"] = one
        return cur

    jsonstore.update_json(FILE, _mut, _blank())
    v = sel_all().get("__global__") or {}
    return [str(x) for x in (v.get("checked") or [])]


def global_checked() -> List[str]:
    v = sel_all().get("__global__") or {}
    return [str(x) for x in (v.get("checked") or [])]


def effective_checked(account_id: str, pool_id: str) -> List[str]:
    """这个账号在当前池子下真正要用的商品 ID 列表。

    selection_scope=global  -> 用全局勾选
    selection_scope=account -> 用这个账号自己的勾选（没勾过就回退全局）
    """
    scope = str(settings().get("selection_scope") or "global")
    if scope == "account":
        one = sel_of(account_id)
        if one.get("pool") == str(pool_id) and one.get("checked"):
            return one["checked"]
    return global_checked()


# ------------------------------------------------------------------ 风控冷却
def _cooldowns() -> Dict[str, float]:
    try:
        doc = jsonstore.read_json(COOLDOWN_FILE, default={}) or {}
        if isinstance(doc, dict):
            return {str(k): float(v or 0) for k, v in doc.items()}
    except Exception:
        pass
    return {}


def set_cooldown(account_id: str, seconds: int = COOLDOWN_SECONDS) -> float:
    """记一个百应号的冷却截止时间（搜索被风控后调用）。返回截止时间戳。"""
    aid = str(account_id or "").strip()
    if not aid:
        return 0.0
    until = time.time() + max(60, int(seconds or COOLDOWN_SECONDS))
    try:
        cur = _cooldowns()
        cur[aid] = until
        jsonstore.write_json(COOLDOWN_FILE, cur)
    except Exception:
        pass
    return until


def cooldown_left(account_id: str) -> int:
    """这个百应号还要冷却多少秒（0=可用）。"""
    aid = str(account_id or "").strip()
    if not aid:
        return 0
    try:
        until = float(_cooldowns().get(aid) or 0)
    except Exception:
        return 0
    left = int(until - time.time())
    return max(0, left)


def clear_cooldown(account_id: str = "") -> None:
    try:
        cur = _cooldowns()
        if account_id:
            cur.pop(str(account_id), None)
        else:
            cur = {}
        jsonstore.write_json(COOLDOWN_FILE, cur)
    except Exception:
        pass
