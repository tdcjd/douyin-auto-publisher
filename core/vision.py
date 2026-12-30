# -*- coding: utf-8 -*-
"""
让 AI 真的"看懂"视频画面再写文案。

做法：用已有的 ffmpeg 从视频里抽几帧 → 交给**视觉模型**描述画面内容
     （默认复用你火山方舟的 Key，方舟上有豆包视觉模型）
     → 把这段描述喂给文案生成器。

任何一步失败都不影响发布 —— 自动退回用素材标签/商品标题来写。
"""
from __future__ import annotations

import base64
import json
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

import config


def _settings() -> Dict[str, Any]:
    try:
        from core import store

        return store.load_settings() or {}
    except Exception:
        return {}


def vision_ready() -> Dict[str, Any]:
    """看看视觉分析能不能用，以及为什么不能用。"""
    st = _settings()
    key = (st.get("ark_api_key") or st.get("vision_api_key") or "").strip()
    base = (st.get("ark_base_url") or st.get("vision_base_url")
            or "https://ark.cn-beijing.volces.com/api/v3").rstrip("/")
    model = (st.get("vision_model") or getattr(config, "VISION_MODEL", "")).strip()
    if not key:
        return {"ok": False, "why": "没有配置火山方舟 API Key（设置 → AI 视频生成设置 里填）"}
    if not model:
        return {"ok": False, "why": "没有配置视觉模型名（设置里的「视觉模型」）"}
    return {"ok": True, "key": key, "base": base, "model": model}


def _frame_data_urls(video: Path, count: int = 3) -> List[str]:
    """抽几帧，转成 base64 data URL（视觉模型要求这么传）。"""
    from core import cover as cover_mod

    frames = cover_mod.extract_frames(video, count=max(2, min(5, count)), width=640)
    out: List[str] = []
    for f in frames[:count]:
        try:
            raw = Path(f["path"]).read_bytes()
            if len(raw) < 800:
                continue
            out.append("data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii"))
        except Exception:
            continue
    # 抽完就把临时帧删掉，别占地方
    try:
        import shutil

        if frames:
            shutil.rmtree(Path(frames[0]["path"]).parent, ignore_errors=True)
    except Exception:
        pass
    return out


def describe_video(video: str, count: int = 3) -> Dict[str, Any]:
    """
    描述视频画面内容。返回 {ok, text, model, why}

    抽帧 + 视觉模型都失败时 ok=False，调用方要能优雅退化。
    """
    v = Path(video)
    if not v.is_file():
        return {"ok": False, "why": "视频文件不存在：%s" % video}

    ready = vision_ready()
    if not ready.get("ok"):
        return {"ok": False, "why": ready.get("why")}

    try:
        imgs = _frame_data_urls(v, count=count)
    except Exception as exc:
        return {"ok": False, "why": "抽帧失败：%s" % exc}
    if not imgs:
        return {"ok": False, "why": "没能从视频里抽出可用的画面"}

    ask = (
        "这是一个抖音带货短视频的几个画面。请用中文简单描述：\n"
        "1) 画面里是什么商品/主体（越具体越好，比如「女童加绒冲锋衣」）\n"
        "2) 主色调和风格（比如「奶油色系、居家场景」）\n"
        "3) 适合打什么人群（比如「宝妈」「学生党」）\n"
        "只输出一段 60 字以内的描述，不要分点、不要客套话。"
    )
    content: List[Dict[str, Any]] = [{"type": "text", "text": ask}]
    for u in imgs:
        content.append({"type": "image_url", "image_url": {"url": u}})

    payload = {
        "model": ready["model"],
        "messages": [{"role": "user", "content": content}],
        "temperature": 0.4,
        "max_tokens": 300,
    }
    try:
        req = urllib.request.Request(
            ready["base"] + "/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + ready["key"]},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=getattr(config, "AGENT_TIMEOUT", 120)) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        text = ((body.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        text = " ".join(str(text).split())[:300]
        if not text:
            return {"ok": False, "why": "视觉模型返回了空内容（模型名可能不对）"}
        return {"ok": True, "text": text, "model": ready["model"]}
    except Exception as exc:
        msg = str(exc)
        if "404" in msg or "not found" in msg.lower() or "model" in msg.lower():
            return {"ok": False, "why": "视觉模型「%s」调不通（模型名可能过期了，"
                                       "去设置里换成方舟控制台上能用的视觉模型）: %s"
                                       % (ready["model"], msg[:120])}
        return {"ok": False, "why": "调用视觉模型失败：%s" % msg[:160]}
