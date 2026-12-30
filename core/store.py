# -*- coding: utf-8 -*-
"""
账号库：本地 JSON 持久化 + 每个账号独立的浏览器资料目录。

账号记录长这样：
{
  "id": "acc_1a2b3c4d",
  "nickname": "小明同学",              # 抖音昵称（用来分辨账号）
  "status": "ready",                   # ready=可发布 / need_login=登录失效 / logging_in=登录中
  "profile_dir": "data/profiles/acc_1a2b3c4d",
  "created_at": 1700000000.0,
  "last_login_at": 1700000000.0,
  "last_publish_at": 0.0,
  "note": ""
}
"""

from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

_LOCK = threading.RLock()


# --------------------------------------------------------------------------
# 低层读写
# --------------------------------------------------------------------------
def ensure_dirs() -> None:
    config.ensure_dirs()
    if not config.ACCOUNTS_FILE.exists():
        _write_raw({"accounts": []})


def _read() -> Dict[str, Any]:
    ensure_dirs()
    try:
        data = json.loads(config.ACCOUNTS_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "accounts" not in data:
            return {"accounts": []}
        return data
    except Exception:
        return {"accounts": []}


def _write_raw(data: Dict[str, Any]) -> None:
    """
    原子写 + 加锁，避免并行任务同时改账号库时丢更新，或被中途杀掉写坏文件。

    jsonstore 会：写临时文件 → fsync → os.replace 原子替换，并留一份 .bak。
    """
    from core import jsonstore

    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    jsonstore.write_json(config.ACCOUNTS_FILE, data, backup=True)


def _write(data: Dict[str, Any]) -> None:
    _write_raw(data)


# --------------------------------------------------------------------------
# 账号 CRUD
# --------------------------------------------------------------------------
def _fix_roles(a: Dict[str, Any]) -> List[str]:
    """兼容旧版 accounts.json：老数据只有 role 字符串、甚至没有 roles。

    没有 roles 时按老字段/资料目录推断，否则选品车下拉会是空的（用户反馈"有账号却选不了"）。
    """
    roles = a.get("roles")
    if isinstance(roles, list) and roles:
        return [str(x) for x in roles if x]
    r = a.get("role") or a.get("kind") or a.get("type")
    if isinstance(r, str) and r.strip():
        return [r.strip()]
    # 老数据：只要登录过（有资料目录）就当豆包+发布都能用
    if a.get("profile_dir"):
        return ["doubao", "publish"]
    return []


def list_accounts(role: Optional[str] = None) -> List[Dict[str, Any]]:
    with _LOCK:
        accounts = _read().get("accounts", [])
    accounts.sort(key=lambda a: a.get("created_at", 0))
    for a in accounts:
        if not (isinstance(a.get("roles"), list) and a["roles"]):
            a["roles"] = _fix_roles(a)
    out = [_decorate(a) for a in accounts]
    if role:
        out = [a for a in out if role in (a.get("roles") or [])]
    return out


def get_account(account_id: str) -> Optional[Dict[str, Any]]:
    with _LOCK:
        for a in _read().get("accounts", []):
            if a.get("id") == account_id:
                return _decorate(a)
    return None


def get_account_raw(account_id: str) -> Optional[Dict[str, Any]]:
    with _LOCK:
        for a in _read().get("accounts", []):
            if a.get("id") == account_id:
                return a
    return None


def norm_nickname(nickname: str) -> str:
    """
    昵称归一化 —— 用来判断"是不是同一个人"。

    为什么不能直接比较：同一个人在不同平台的昵称经常有细微差别 ——
    前后空格、全角半角、emoji、装饰符号、大小写。
    精确比较会把这些都当成不同账号，于是**合并失败、账号库里出现重复**。
    """
    import re as _re
    import unicodedata

    t = str(nickname or "")
    t = unicodedata.normalize("NFKC", t)          # 全角 -> 半角
    t = _re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", t)   # 零宽字符
    # 去掉 emoji 与各种装饰符号
    t = _re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]", "", t)
    t = t.strip().strip("@#☆★·•-—_|丨")
    t = _re.sub(r"\s+", "", t)                    # 去掉所有空白
    return t.lower()


def find_by_nickname(nickname: str, exclude_id: str = "") -> Optional[Dict[str, Any]]:
    """按昵称找账号。先精确，再归一化后比较（避免因空格/表情导致合并失败）。"""
    if not nickname:
        return None
    want_raw = str(nickname).strip()
    want_norm = norm_nickname(nickname)
    accounts = list_accounts()

    def _skip(a):
        return bool(exclude_id) and str(a.get("id") or "") == str(exclude_id)

    for a in accounts:                                     # ① 精确
        if _skip(a):
            continue
        if (a.get("nickname") or "").strip() == want_raw:
            return a
    if not want_norm:
        return None
    for a in accounts:                                     # ② 归一化
        if _skip(a):
            continue
        if norm_nickname(a.get("nickname")) == want_norm:
            return a
    # ③ 兜底：一方包含另一方（处理"昵称后缀带小尾巴"的情况），要求长度够长避免误判
    if len(want_norm) >= 4:
        for a in accounts:
            if _skip(a):
                continue
            other = norm_nickname(a.get("nickname"))
            if other and (want_norm in other or other in want_norm):
                return a
    return None


def add_account(
    nickname: str = "",
    status: str = "logging_in",
    note: str = "",
    roles: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """新增一个账号槽位（登录成功后会把昵称补上）。roles 决定它能干什么。"""
    ensure_dirs()
    use_roles = [r for r in (roles or [config.ROLE_PUBLISH]) if r in config.ROLES]
    if not use_roles:
        use_roles = [config.ROLE_PUBLISH]
    account = {
        "id": "acc_" + uuid.uuid4().hex[:10],
        "nickname": nickname,
        "status": status,
        "roles": use_roles,
        "profile_dir": "",
        "created_at": time.time(),
        "last_login_at": 0.0,
        "last_publish_at": 0.0,
        "note": note,
    }
    account["profile_dir"] = str(profile_path(account["id"]))
    with _LOCK:
        data = _read()
        data.setdefault("accounts", []).append(account)
        _write(data)
    return _decorate(account)


def update_account(account_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    # ★ 2026-11-04：检测/登录成功（status=ready）时，必须把「登录失效」的痕迹清掉，
    #   否则 _decorate 里 need_login = ... or bool(login_expired_at) 永远为真，
    #   界面就一直显示"需要登录"（用户反馈：检测成功还是需要登录）。
    if str(fields.get("status") or "") == "ready":
        fields["login_expired_at"] = 0.0
        fields["login_expired_reason"] = ""
    with _LOCK:
        data = _read()
        for a in data.get("accounts", []):
            if a.get("id") == account_id:
                a.update(fields)
                _write(data)
                return _decorate(a)
    return None


def delete_account(account_id: str, remove_profile: bool = True, backup: bool = True) -> bool:
    """
    删除账号记录。

    backup=True（默认）时**不会**真的删掉浏览器资料目录，而是移动到
    data/trash/ 里保留 TRASH_KEEP_DAYS 天 —— 删掉登录态就得重新扫码，留个后悔药。
    自检 / 批量清理这种明确不需要恢复的场景可以传 backup=False。
    """
    removed = None
    with _LOCK:
        data = _read()
        accounts = data.get("accounts", [])
        kept = []
        for a in accounts:
            if a.get("id") == account_id:
                removed = a
            else:
                kept.append(a)
        if removed is None:
            return False
        data["accounts"] = kept
        _write(data)

    if remove_profile:
        # ★★★ 永远不销毁登录资料 ★★★
        #
        # 用户为了这个丢了三次号（豆包登录态全废）。
        # 原来 backup=False 时会 shutil.rmtree 直接删掉资料目录，
        # 而登录流程正是用 backup=False 调的 —— 一"判定失败"就把资料清空，
        # 清空后 Chrome 重开又生成一个全新的 Local State（cookie 密钥被换掉），
        # 于是就算把目录捞回来，登录态也永远救不回来了。
        #
        # 所以这里**无论 backup 传什么，都只移到回收站**，绝不 rmtree。
        try:
            _trash_profile(account_id)
        except Exception:
            # 连移到回收站都失败，也**绝不删**，就留在原地
            pass
    return True


# --------------------------------------------------------------------------
# 浏览器资料目录
# --------------------------------------------------------------------------
def profile_path(account_id: str) -> Path:
    return config.PROFILE_DIR / account_id


def _trash_profile(account_id: str) -> None:
    """把资料目录移进回收站目录，而不是直接抹掉。"""
    src = profile_path(account_id)
    if not src.exists():
        return
    try:
        config.TRASH_DIR.mkdir(parents=True, exist_ok=True)
        dst = config.TRASH_DIR / ("%s_%d" % (account_id, int(time.time())))
        src.rename(dst)          # 同一个盘，瞬间完成
    except Exception:
        # ★ 搬家失败也**绝不销毁**（以前这里是 rmtree，直接抹掉登录资料，
        #   用户因此丢了三次号）。
        #   退而求其次：复制进回收站；复制也失败就**原地保留**。
        try:
            dst2 = config.TRASH_DIR / ("%s_%d_c" % (account_id, int(time.time())))
            shutil.copytree(str(src), str(dst2))
        except Exception:
            pass      # 留在原地，什么都不删


def purge_trash(days: Optional[int] = None) -> int:
    """清掉回收站里超过保留期的资料目录，返回清掉的数量。"""
    days = config.TRASH_KEEP_DAYS if days is None else days
    if not config.TRASH_DIR.exists():
        return 0
    deadline = time.time() - days * 86400
    removed = 0
    for p in config.TRASH_DIR.iterdir():
        try:
            if p.stat().st_mtime < deadline:
                shutil.rmtree(p, ignore_errors=True)
                removed += 1
        except Exception:
            continue
    return removed


def list_trash() -> List[Dict[str, Any]]:
    """列出回收站里的资料目录（可以手动把目录名改回账号 id 来恢复）。"""
    if not config.TRASH_DIR.exists():
        return []
    items = []
    for p in config.TRASH_DIR.iterdir():
        try:
            items.append(
                {
                    "name": p.name,
                    "account_id": p.name.rsplit("_", 1)[0],
                    "size_mb": round(_dir_size(p) / 1048576, 1),
                    "mtime": p.stat().st_mtime,
                }
            )
        except Exception:
            continue
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


def _dir_size(path: Path) -> int:
    total = 0
    try:
        for f in path.rglob("*"):
            if f.is_file():
                total += f.stat().st_size
    except Exception:
        pass
    return total


# --------------------------------------------------------------------------
# 头像
# --------------------------------------------------------------------------
def avatar_path(account_id: str) -> Path:
    return config.AVATAR_DIR / ("%s.png" % account_id)


def save_avatar(account_id: str, data: bytes) -> Optional[str]:
    """把头像图片字节落盘，返回相对 URL。"""
    if not data:
        return None
    try:
        config.AVATAR_DIR.mkdir(parents=True, exist_ok=True)
        path = avatar_path(account_id)
        path.write_bytes(data)
        # 记一个时间戳，前端用它破缓存
        update_account(account_id, avatar_ts=time.time())
        return "/avatars/%s.png?t=%d" % (account_id, int(time.time()))
    except Exception:
        return None


def clear_avatar(account_id: str) -> None:
    try:
        avatar_path(account_id).unlink(missing_ok=True)
    except Exception:
        pass


# --------------------------------------------------------------------------
# 设置（DeepSeek Key、默认发布方式等）
# --------------------------------------------------------------------------
DEFAULT_SETTINGS: Dict[str, Any] = {
    # ★ 口播语音（qwen3-tts-flash）
    "tts_enabled": False,
    "tts_provider": "volc",
    "tts_instruct": "",
    "volc_api_key": "",
    "volc_speaker": "zh_female_vv_uranus_bigtts",
    "tts_api_key": "",
    "tts_voice": "Cherry",
    "tts_language": "Chinese",
    "tts_rate": 1.0,
    "tts_seconds": 0,
    # ★ 2026-11-17：口播混音电平（设置页可调）
    "tts_gain_db": config.TTS_VOICE_GAIN_DB,
    "tts_bg_gain": config.TTS_BG_GAIN,

    "deepseek_api_key": "",
    "deepseek_base_url": config.DEEPSEEK_BASE_URL,
    "deepseek_model": config.DEEPSEEK_MODEL,
    "default_publish_mode": config.MODE_PARALLEL,
    "agent_extra_prompt": "",
    # ---------------- AI 视频生成 ----------------
    "video_provider": "",                       # "" / "agnes" / "ark" / "dashscope"
    "video_duration": config.VIDEO_DEFAULT_DURATION,
    "video_resolution": config.VIDEO_DEFAULT_RESOLUTION,
    "video_ratio": config.VIDEO_DEFAULT_RATIO,
    "agnes_api_key": "",
    "agnes_base_url": "https://apihub.agnes-ai.com/v1",
    "agnes_model": "agnes-video-2.5",
    "ark_api_key": "",
    "ark_base_url": "https://ark.cn-beijing.volces.com/api/v3",
    "ark_model": "doubao-seedance-1-5-pro-251215",
    "vision_model": "doubao-1.5-vision-pro-32k",
    "dashscope_api_key": "",
    "dashscope_base_url": "https://dashscope.aliyuncs.com",
    "dashscope_model_i2v": "wanx2.1-i2v-turbo",
    "dashscope_model_t2v": "wanx2.1-t2v-turbo",
    # ---------------- 百应选品 / 购物车 ----------------
    "buyin_account_id": "",                     # 用哪个账号的资料登录百应（空 = 第一个可用账号）
    "cart_enabled_by_default": False,           # 控制台发布时默认是否挂购物车
    # ---------------- 千川 API（巨量引擎开放平台） ----------------
    "oceanengine_app_id": "",                   # 应用 AppID
    "oceanengine_secret": "",                   # 应用 Secret
    "oceanengine_advertiser_id": "",            # 千川账户 ID（广告主 ID）
    "oceanengine_auth_code": "",                # 授权回调里的 code（一次性，可选）
    "oceanengine_refresh_token": "",            # 换过 Token 后存这里，下次自动续期
}

# 这些字段是密钥，对外一律不回显明文
SECRET_FIELDS = ("tts_api_key", "volc_api_key", "deepseek_api_key", "agnes_api_key", "ark_api_key",
                 "dashscope_api_key", "oceanengine_secret",
                 "oceanengine_refresh_token")


# 已经下线的模型 ID -> 现在有效的替代品。
# 用户存的是旧模型时会自动换掉，免得一生成就报「模型已过期」。
DEPRECATED_MODELS = {
    "doubao-seedance-1-0-lite-i2v-250428": "doubao-seedance-1-5-pro-251215",
    "doubao-seedance-1-0-lite-t2v-250428": "doubao-seedance-1-5-pro-251215",
    "doubao-seedance-1-0-pro-250528": "doubao-seedance-1-0-pro-fast-250528",
}


def _migrate_settings(data: Dict[str, Any]) -> Dict[str, Any]:
    """把保存下来的旧配置升级到当前可用的值。"""
    for key in ("ark_model", "dashscope_model_i2v", "dashscope_model_t2v", "agnes_model"):
        cur = (data.get(key) or "").strip()
        if cur in DEPRECATED_MODELS:
            data[key] = DEPRECATED_MODELS[cur]
    return data


def load_settings() -> Dict[str, Any]:
    data = dict(DEFAULT_SETTINGS)
    try:
        if config.SETTINGS_FILE.exists():
            saved = json.loads(config.SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                data.update(saved)
    except Exception:
        pass
    data = _migrate_settings(data)
    # 环境变量优先级最低，只在没配置时兜底
    if not data.get("deepseek_api_key") and config.DEEPSEEK_API_KEY:
        data["deepseek_api_key"] = config.DEEPSEEK_API_KEY
    return data


def save_settings(patch: Dict[str, Any]) -> Dict[str, Any]:
    with _LOCK:
        data = load_settings()
        for k, v in (patch or {}).items():
            if k in DEFAULT_SETTINGS:
                data[k] = v
        config.SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        from core import jsonstore

        jsonstore.write_json(config.SETTINGS_FILE, data, backup=True)
    return data


def public_settings() -> Dict[str, Any]:
    """给前端用：所有密钥只回显"是否已配置 + 尾号"，绝不返回明文。"""
    data = load_settings()
    out = dict(data)
    for field in SECRET_FIELDS:
        value = (data.get(field) or "").strip()
        out[field] = ""
        out[field + "_set"] = bool(value)
        out[field + "_hint"] = ("****" + value[-4:]) if len(value) >= 4 else ""
    # 兼容旧前端字段名
    out["has_api_key"] = out["deepseek_api_key_set"]
    out["api_key_hint"] = out["deepseek_api_key_hint"]
    return out


def profile_ready(account_id: str) -> bool:
    """资料目录里有内容，说明曾经登录过。"""
    p = profile_path(account_id)
    try:
        return p.is_dir() and any(p.iterdir())
    except Exception:
        return False


def merge_profiles(target_id: str, source_id: str) -> None:
    """
    同昵称账号合并：把新登录的资料目录用去替换旧的。
    （扫码登录后新目录里的登录态是最新的）
    """
    target = profile_path(target_id)
    source = profile_path(source_id)
    if not source.exists():
        return
    backup = target.with_name(target.name + ".bak")
    try:
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        if target.exists():
            target.rename(backup)
        source.rename(target)
        shutil.rmtree(backup, ignore_errors=True)
    except Exception:
        # 出错就回滚，保证老账号至少不坏
        if not target.exists() and backup.exists():
            try:
                backup.rename(target)
            except Exception:
                pass


# --------------------------------------------------------------------------
# 展示用
# --------------------------------------------------------------------------
def mark_login_expired(account: Dict[str, Any], reason: str = "") -> Optional[Dict[str, Any]]:
    """
    把账号标记为「登录态失效，需要重新登录」。

    什么时候调用：操作类任务（发布/检测/选品/生成）发现没登录时。
    这样界面上会立刻提醒是哪些号过期了，而不是等用户自己发现。
    """
    if not account:
        return None
    aid = account.get("id")
    if not aid:
        return None
    acc = get_account(aid)
    if acc is None:
        return None
    if acc.get("status") == "need_login" and acc.get("login_expired_reason"):
        return acc                      # 已经是这个状态，别重复写盘
    fields = {
        "status": "need_login",
        "login_expired_at": time.time(),
        "login_expired_reason": (reason or "")[:300],
    }
    return update_account(aid, **fields)


def clear_login_expired(account_id: str) -> Optional[Dict[str, Any]]:
    """登录成功后清掉「过期」标记。"""
    acc = get_account(account_id)
    if acc is None:
        return None
    return update_account(account_id, status="ready", login_expired_at=0.0,
                          login_expired_reason="")


def list_need_login() -> List[Dict[str, Any]]:
    """列出所有需要重新登录的账号（界面提醒用）。"""
    return [a for a in list_accounts() if a.get("need_login")]


def _decorate(account: Dict[str, Any]) -> Dict[str, Any]:
    a = dict(account)
    a.setdefault("note", "")
    a.setdefault("last_publish_at", 0.0)
    a.setdefault("avatar_ts", 0.0)
    a.setdefault("avatar_url", "")
    # ★ 购物车额度用完的标识（发布页提示「购物车视频数量已达限额」时打上）
    a.setdefault("cart_limit", False)
    a.setdefault("cart_limit_text", "")
    a.setdefault("cart_limit_at", 0.0)
    # 老数据没有 roles 字段，默认当发布号
    roles = [r for r in (a.get("roles") or []) if r in config.ROLES] or [config.ROLE_PUBLISH]
    a["roles"] = roles
    a["role_text"] = " / ".join(config.ROLE_LABELS.get(r, r) for r in roles)
    a["role_short"] = " ".join(config.ROLE_SHORT.get(r, r) for r in roles)
    a["is_publish"] = config.ROLE_PUBLISH in roles
    a["is_buyin"] = config.ROLE_BUYIN in roles
    a["is_doubao"] = config.ROLE_DOUBAO in roles
    a["has_profile"] = profile_ready(a.get("id", ""))
    nickname = (a.get("nickname") or "").strip()
    if nickname:
        a["display_name"] = nickname
    else:
        # 名字都没有 = 这次登录没走完，标清楚是残留记录，方便用户一眼认出来删掉
        a["display_name"] = "未完成登录 · " + a.get("id", "")[-4:]
        a["is_incomplete"] = True
    a.setdefault("is_incomplete", False)
    # 本地有头像文件就用本地图（抖音的 URL 会过期）
    aid = a.get("id", "")
    if aid and avatar_path(aid).is_file():
        a["avatar_url"] = "/avatars/%s.png?v=%d" % (aid, int(a.get("avatar_ts") or 0))
    # ★ status=ready 时不要再被残留的 login_expired_at 干扰
    a["need_login"] = bool(
        a.get("status") == "need_login"
        or (a.get("login_expired_at") and a.get("status") != "ready")
    )
    a["status_text"] = {
        "ready": "已登录",
        "need_login": "登录已失效",
        "logging_in": "登录中…",
        "unknown": "未检测",
    }.get(a.get("status", ""), a.get("status", ""))
    return a

# --------------------------------------------------------------------------
# 同名账号合并
# --------------------------------------------------------------------------
def find_duplicates() -> List[Dict[str, Any]]:
    """
    找出"同一个号被记成了多条"的情况（按昵称分组，组内 >1 条）。

    为什么会出现：以前新增账号时如果昵称已存在，只会合并登录态、
    不会补角色，于是同一个抖音号在库里躺了多条。
    """
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for a in list_accounts():
        name = (a.get("nickname") or "").strip()
        if not name:
            continue
        groups.setdefault(name, []).append(a)
    return [
        {"nickname": name, "count": len(items), "accounts": items}
        for name, items in groups.items()
        if len(items) > 1
    ]


def merge_after_login(nickname: str = "") -> Dict[str, Any]:
    """
    登录成功后调用：把这次登录产生的同名账号合并回已有账号。

    返回 {merged, keeper_id, nickname}
    """
    if nickname:
        target = find_by_nickname(nickname)
        if target is None:
            return {"merged": False, "nickname": nickname}
        groups = merge_duplicates(nickname=nickname, dry_run=False)
        return {"merged": bool(groups), "keeper_id": target.get("id"),
                "nickname": nickname, "groups": groups}
    groups = merge_duplicates(dry_run=False)
    return {"merged": bool(groups), "groups": groups}


def merge_duplicates(nickname: str = "", dry_run: bool = False) -> List[Dict[str, Any]]:
    """
    把同名的多条记录合并成一条：

      * **角色取并集**（发布 + 百应 + 豆包，一个都不丢）
      * 保留资料最全的那条（优先有头像/能登录的），其余的登录资料并过去
      * 其余记录从库里移除（资料进回收站，不是硬删）

    nickname 留空＝处理所有重复项。dry_run=True 只报告不动手。
    返回合并报告列表。
    """
    reports: List[Dict[str, Any]] = []
    dups = find_duplicates()
    if nickname:
        dups = [d for d in dups if d["nickname"] == nickname]
    if not dups:
        return reports

    for group in dups:
        items = group["accounts"]
        # 保留哪条：有头像的 > 角色多的 > 建得早的
        def keep_score(a):
            return (
                1 if a.get("avatar_url") else 0,
                len(a.get("roles") or []),
                1 if a.get("has_profile") else 0,
                -(a.get("created_at") or 0),
            )

        items_sorted = sorted(items, key=keep_score, reverse=True)
        keeper = items_sorted[0]
        drops = items_sorted[1:]

        roles = set(keeper.get("roles") or [])
        for d in drops:
            roles |= set(d.get("roles") or [])
        merged_roles = sorted(r for r in roles if r in config.ROLES)
        if not merged_roles:
            merged_roles = [config.ROLE_PUBLISH]

        report = {
            "nickname": group["nickname"],
            "kept": keeper["id"],
            "dropped": [d["id"] for d in drops],
            "roles": merged_roles,
            "role_text": " / ".join(config.ROLE_LABELS.get(r, r) for r in merged_roles),
            "dry_run": dry_run,
        }
        if not dry_run:
            for d in drops:
                # 把被合并那条的登录资料并到保留那条上（保登录态不丢）
                try:
                    if not profile_ready(keeper["id"]) and profile_ready(d["id"]):
                        merge_profiles(keeper["id"], d["id"])
                except Exception:
                    pass
            update_account(
                keeper["id"],
                nickname=group["nickname"],
                roles=merged_roles,
                status=keeper.get("status") or "ready",
                last_login_at=max(
                    [keeper.get("last_login_at") or 0] + [d.get("last_login_at") or 0 for d in drops]
                ),
            )
            for d in drops:
                delete_account(d["id"], backup=True)
        reports.append(report)
    return reports


def nickname_is_real(nickname: str) -> bool:
    """判断昵称是不是"真昵称"。

    为什么需要：登录失败/抓不到昵称时我们会写占位名
    （豆包账号-1234 / 百应账号-1234 / 抖音账号-1234 / 千川号），
    还有豆包默认的「用户12345678」。这些名字**不能用来合并账号**，
    否则会把两个不同的人并成一条（历史上就出过"添加后账号消失"）。
    """
    n = str(nickname or "").strip()
    if not n:
        return False
    import re as _re
    for pat in (r"^豆包账号-\w{2,8}$", r"^百应账号-\w{2,8}$",
                r"^抖音账号-\w{2,8}$", r"^千川号$", r"^新豆包$", r"^新发布$",
                r"^新百应$", r"^新抖音$", r"^新千川$"):
        try:
            if _re.match(pat, n):
                return False
        except Exception:
            pass
    # 豆包默认昵称：用户 + 6~12 位数字
    if n.startswith("用户"):
        _digits = n[2:]
        if _digits.isdigit() and 6 <= len(_digits) <= 12:
            return False
    return len(n) >= 2
