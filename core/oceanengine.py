# -*- coding: utf-8 -*-
"""千川 API 客户端（巨量引擎开放平台）—— 第一版：换 Token + 读账户信息。

用法：
    from core import oceanengine
    oceanengine.test_connection()          # 设置页「测试连接」
    oceanengine.access_token()             # 拿有效 token（自动缓存/续期）

设置里要填：oceanengine_app_id / oceanengine_secret /
           oceanengine_advertiser_id / (可选) oceanengine_auth_code
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

import config

OAUTH_URL = "https://api.oceanengine.com/open_api/oauth2/access_token/"
REFRESH_URL = "https://api.oceanengine.com/open_api/oauth2/refresh_token/"
ADV_INFO_URL = "https://api.oceanengine.com/open_api/2/advertiser/info/"

CACHE = config.DATA_DIR / "oceanengine_token.json"


# ---------------------------------------------------------------------------
# 设置读写
# ---------------------------------------------------------------------------
def _settings() -> Dict[str, Any]:
    from core import store

    st = store.public_settings() or {}
    raw = store.load_settings() or {}
    out = {
        "app_id": str(raw.get("oceanengine_app_id") or st.get("oceanengine_app_id") or "").strip(),
        "secret": str(raw.get("oceanengine_secret") or "").strip(),
        "advertiser_id": str(raw.get("oceanengine_advertiser_id")
                             or st.get("oceanengine_advertiser_id") or "").strip(),
        "auth_code": str(raw.get("oceanengine_auth_code") or "").strip(),
        "refresh_token": str(raw.get("oceanengine_refresh_token") or "").strip(),
    }
    return out


def configured() -> bool:
    s = _settings()
    return bool(s["app_id"] and s["secret"])


# ---------------------------------------------------------------------------
# Token
# ---------------------------------------------------------------------------
def _read_cache() -> Dict[str, Any]:
    try:
        if CACHE.is_file():
            d = json.loads(CACHE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    return {}


def _write_cache(d: Dict[str, Any]) -> None:
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(d, ensure_ascii=False, indent=2),
                         encoding="utf-8")
    except Exception:
        pass


def _post(url: str, data: Dict[str, Any]) -> Dict[str, Any]:
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        txt = ""
        try:
            txt = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        return {"code": exc.code, "message": txt[:300] or str(exc)}


def access_token(force: bool = False, log=None) -> Dict[str, Any]:
    """
    返回 {"ok": bool, "token": str, "expires_at": ts, "how": ..., "error": ...}
    优先用缓存 -> refresh_token -> auth_code -> client_credentials
    """
    cached = _read_cache()
    now = time.time()
    if not force and cached.get("token") and float(cached.get("expires_at") or 0) > now + 60:
        return {"ok": True, "token": cached["token"], "how": "缓存",
                "expires_at": cached.get("expires_at")}

    s = _settings()
    if not (s["app_id"] and s["secret"]):
        return {"ok": False, "error": "还没填 AppID / Secret（设置页 → 千川 API）"}

    # ① refresh_token 续期
    rt = cached.get("refresh_token") or s["refresh_token"]
    if rt:
        d = _post(REFRESH_URL, {"app_id": s["app_id"], "secret": s["secret"],
                                "grant_type": "refresh_token",
                                "refresh_token": rt})
        tk = _extract_token(d)
        if tk:
            tk["how"] = "refresh_token"
            _write_cache(tk)
            if log:
                log("  千川 API：用 refresh_token 换到了新 Token")
            return {"ok": True, **tk}

    # ② auth_code 换 Token
    if s["auth_code"]:
        d = _post(OAUTH_URL, {"app_id": s["app_id"], "secret": s["secret"],
                              "grant_type": "auth_code",
                              "auth_code": s["auth_code"]})
        tk = _extract_token(d)
        if tk:
            tk["how"] = "auth_code"
            _write_cache(tk)
            if log:
                log("  千川 API：用 auth_code 换到了 Token")
            return {"ok": True, **tk}

    # ③ client_credentials（部分应用可用，不给 refresh_token 时）
    d = _post(OAUTH_URL, {"app_id": s["app_id"], "secret": s["secret"],
                          "grant_type": "client_credentials"})
    tk = _extract_token(d)
    if tk:
        tk["how"] = "client_credentials"
        _write_cache(tk)
        if log:
            log("  千川 API：用 client_credentials 换到了 Token")
        return {"ok": True, **tk}

    msg = (d.get("message") or d.get("error") or "换 Token 失败") if isinstance(d, dict) else "换 Token 失败"
    return {"ok": False, "error": str(msg)[:200], "raw": d}


def _extract_token(d: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(d, dict):
        return None
    data = d.get("data") if isinstance(d.get("data"), dict) else d
    tk = str((data or {}).get("access_token") or "").strip()
    if not tk:
        return None
    exp = (data or {}).get("expires_in") or 0
    try:
        exp = float(exp)
    except Exception:
        exp = 0.0
    return {"token": tk,
            "expires_at": time.time() + (exp if exp > 0 else 24 * 3600),
            "refresh_token": str((data or {}).get("refresh_token") or "").strip(),
            "advertiser_ids": (data or {}).get("advertiser_ids") or []}


# ---------------------------------------------------------------------------
# 读账户信息（验证 Token 是否真的能用）
# ---------------------------------------------------------------------------
def _get(url: str, token: str, params: Dict[str, Any]) -> Dict[str, Any]:
    q = urllib.parse.urlencode(params)
    req = urllib.request.Request("%s?%s" % (url, q), method="GET",
                                 headers={"Access-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return {"code": exc.code,
                    "message": exc.read().decode("utf-8", "replace")[:300]}
        except Exception:
            return {"code": exc.code, "message": str(exc)}


def test_connection(log=None) -> Dict[str, Any]:
    """设置页「测试连接」：换 Token + 拉一次账户信息。"""
    s = _settings()
    out: Dict[str, Any] = {"ok": False, "configured": configured(),
                           "advertiser_id": s["advertiser_id"]}
    if not out["configured"]:
        out["error"] = "还没填 AppID / Secret"
        return out
    tk = access_token(force=True, log=log)
    if not tk.get("ok"):
        out["error"] = tk.get("error") or "换 Token 失败"
        out["raw"] = tk.get("raw")
        return out
    out["token_ok"] = True
    out["how"] = tk.get("how")
    out["advertiser_ids"] = tk.get("advertiser_ids") or []
    token = tk["token"]

    adv = s["advertiser_id"] or ",".join(
        str(x) for x in (out["advertiser_ids"] or [])[:1])
    if adv:
        d = _get(ADV_INFO_URL, token, {"advertiser_ids": json.dumps([adv])})
        if isinstance(d, dict) and d.get("code") == 0:
            lst = ((d.get("data") or {}).get("list") or [])
            out["ok"] = True
            if lst:
                a = lst[0]
                out["name"] = a.get("name") or a.get("advertiser_name") or ""
                out["balance"] = a.get("balance") or 0
                out["status"] = a.get("status") or ""
            if not s["advertiser_id"]:
                out["advertiser_id"] = adv
                out["hint"] = "检测到账户 ID，已回填：%s" % adv
        else:
            out["error"] = "读账户信息失败：%s" % str(
                (d or {}).get("message") or d)[:160]
            out["token_ok"] = True
    else:
        out["ok"] = True
        out["hint"] = "Token 可用，但没填广告主 ID"
    return out
