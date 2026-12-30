# -*- coding: utf-8 -*-
"""
AI 写文案 —— 一键生成「标题 + 描述 + 话题标签」。

界面控制台里点一下，或对智能体说「帮我写个标题文案」都行。

上下文来源（有多少用多少，越全写得越准）：
  * 素材库里的标签 / 分组 / 备注
  * 购物车里那个商品的标题（从链接库反查）
  * 文案模板库里同类模板当风格参考（会让 AI 学着写，而不是另起一套）
  * 用户自己补充的关键词

没配 DeepSeek Key 时不会卡住 —— 退回用模板库直接拼一个。
"""

from __future__ import annotations

import json
import re
import urllib.request
from typing import Any, Dict, List, Optional

import config

SYSTEM = (
    "你是抖音带货短视频的运营，写标题和文案很在行。"
    "风格：口语化、有钩子、不夸张违规（不要'最''第一''绝对'这类极限词），"
    "不要书名号，不要 emoji 堆砌。只输出 JSON，不要任何解释。"
)


def _settings() -> Dict[str, Any]:
    try:
        from core import store

        return store.load_settings() or {}
    except Exception:
        return {}


def _templates_for_style(limit: int = 4) -> List[str]:
    """拿模板库里已有的写法当风格参考。"""
    try:
        from core import templates as tpl

        out = []
        for it in tpl.list_templates()[:limit]:
            t = (it.get("text") or "").strip()
            if t:
                out.append("[%s] %s" % (tpl.KIND_LABELS.get(it.get("kind"), ""), t))
        return out
    except Exception:
        return []


def _media_context(files: List[str]) -> Dict[str, Any]:
    """从素材库里把选中素材的标签/备注挖出来当上下文。"""
    ctx: Dict[str, Any] = {"names": [], "tags": [], "notes": [], "groups": []}
    try:
        from core import media

        for f in files or []:
            name = str(f).replace("\\", "/").split("/")[-1]
            if not name:
                continue
            ctx["names"].append(name)
            meta = media.get_meta(name)
            for t in (meta.get("tags") or []):
                if t not in ctx["tags"]:
                    ctx["tags"].append(t)
            if meta.get("note"):
                ctx["notes"].append(meta["note"])
            if meta.get("group"):
                ctx["groups"].append(meta["group"])
    except Exception:
        pass
    return ctx


def _cart_title(cart: str) -> str:
    """购物车链接对应的商品标题（从链接库反查）。"""
    if not cart:
        return ""
    try:
        from core import links as links_mod

        for it in links_mod.list_links():
            if (it.get("url") or "").strip() == cart.strip():
                return (it.get("title") or "").strip()
    except Exception:
        pass
    return ""


def _keywords_from_names(names: List[str]) -> List[str]:
    """素材文件名里能看出来的品类词（比如 buyin_女装_xxx -> 女装）。"""
    words: List[str] = []
    for n in names:
        for part in re.split(r"[_\-. ]+", n):
            if len(part) >= 2 and re.search(r"[\u4e00-\u9fff]", part) and part not in words:
                words.append(part)
    return words[:6]


def _ask_deepseek(ctx: Dict[str, Any], hint: str) -> Optional[Dict[str, Any]]:
    st = _settings()
    key = (st.get("deepseek_api_key") or "").strip()
    if not key:
        return None
    base = (st.get("deepseek_base_url") or "https://api.deepseek.com").rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    model = st.get("deepseek_model") or "deepseek-chat"

    facts = []
    if ctx.get("video_desc"):
        facts.append("**视频画面内容（这是最准的信息，优先参考）**：%s" % ctx["video_desc"])
    if ctx.get("product_title"):
        facts.append("带货商品：%s" % ctx["product_title"])
    if ctx.get("tags"):
        facts.append("素材标签：%s" % "、".join(ctx["tags"]))
    if ctx.get("groups"):
        facts.append("分组：%s" % "、".join(ctx["groups"]))
    if ctx.get("notes"):
        facts.append("素材备注：%s" % "；".join(ctx["notes"][:3]))
    if ctx.get("keywords"):
        facts.append("关键词线索：%s" % "、".join(ctx["keywords"]))
    if ctx.get("names"):
        facts.append("文件名：%s" % "、".join(ctx["names"][:3]))
    if hint:
        facts.append("用户补充要求：%s" % hint)
    if ctx.get("styles"):
        facts.append("参考以下已有写法（学着这个路子写）：\n" + "\n".join(ctx["styles"]))

    if not facts:
        facts.append("没有任何素材信息，写一条通用的带货短视频文案，品类用「好物」")

    max_title = int(getattr(config, "COPY_TITLE_MAX", 15))
    user = (
        "根据下面的信息，写一套抖音带货短视频的标题、描述和话题标签。\n\n"
        + "\n".join("- " + f for f in facts)
        + "\n\n要求：\n"
        + "1) title：**不超过 %d 个字**（硬要求：发布时还要带话题标签，总长度有限），"
          "有钩子，别用极限词，不要 emoji\n" % max_title
        + "2) caption：60~120 字，口语化，2~3 句话，可以带 1~2 个 emoji，"
          "最后自然引导一句（比如「有需要的看左下角」）\n"
        + "3) tags：3~6 个话题标签，**不要带 # 号**，每个 2~8 字\n\n"
        + '只输出这样的 JSON：{"title": "...", "caption": "...", "tags": ["...", "..."]}'
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": user},
        ],
        "temperature": 0.85,
        "max_tokens": 700,
    }
    try:
        req = urllib.request.Request(
            base + "/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=getattr(config, "AGENT_TIMEOUT", 120)) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        text = ((body.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return _parse_json(text)
    except Exception:
        return None


def _parse_json(text: str) -> Optional[Dict[str, Any]]:
    """从模型回复里抠出 JSON（有的模型会包 ```json）。"""
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?|```$", "", t, flags=re.M).strip()
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except Exception:
        return None
    title = str(data.get("title") or "").strip()[:int(getattr(config, "COPY_TITLE_MAX", 20))]
    caption = str(data.get("caption") or "").strip()[:1000]
    tags = []
    for t2 in (data.get("tags") or []):
        t2 = str(t2).strip().lstrip("#").strip()
        if t2 and t2 not in tags:
            tags.append(t2[:12])
    if not title and not caption:
        return None
    return {"title": title, "caption": caption, "tags": tags[:8]}


def _fallback(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """没配 Key 或调用失败：用模板库拼一个，保证按钮永远有输出。"""
    product = ctx.get("product_title") or ""
    words = ctx.get("keywords") or []
    # 优先用画面描述里的主体（比文件名准）
    desc = (ctx.get("video_desc") or "").strip()
    subj = product or (desc[:14] if desc else "") or ("、".join(ctx.get("tags") or []) or
                                                      (words[0] if words else "好物"))
    try:
        from core import templates as tpl

        tpls = tpl.list_templates(kind="title")
        if tpls:
            title = tpl.render(tpls[0]["text"], 商品名=subj[:14], 卖点="实用又好看",
                               人群="宝妈", 关键词=subj[:10])
        else:
            title = "%s，用过都说值" % subj[:12]
        caps = tpl.list_templates(kind="caption")
        if caps:
            caption = tpl.render(caps[0]["text"], 商品名=subj[:14], 卖点="细节做得很到位",
                                 天数="7", 真实感受="手感比想象中好")
        else:
            caption = "%s真的可以，%s。有需要的看左下角～" % (subj[:14], "实用又好看")
        tagt = tpl.list_templates(kind="tag")
        tags = (tagt[0]["text"].split() if tagt else ["好物推荐", "种草", "必备"])
    except Exception:
        title = "%s，用过都说值" % subj[:14]
        caption = "%s真的可以，细节很到位。有需要的看左下角～" % subj[:14]
        tags = ["好物推荐", "种草", "必备"]
    return {"title": title[:int(getattr(config, "COPY_TITLE_MAX", 20))],
            "caption": caption[:1000], "tags": tags[:8], "source": "template", "note": "没有配 DeepSeek Key（或调用失败），"
                                          "用模板库拼了一套。配好 Key 就能让 AI 现写。"}


def _analyze_video(files: List[str]) -> Dict[str, Any]:
    """挑一个视频文件，让视觉模型描述画面。失败返回 {}。"""
    if not getattr(config, "COPY_ANALYZE_VIDEO", True):
        return {}
    try:
        from core import media as media_mod
        from core import vision

        video = None
        for f in files or []:
            name = str(f).replace("\\", "/").split("/")[-1]
            for base in (config.UPLOAD_DIR, config.GEN_DIR):
                cand = Path(base) / name
                if cand.is_file() and cand.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv", ".avi"):
                    video = cand
                    break
            if video:
                break
            hit = media_mod.find_media(name) if hasattr(media_mod, "find_media") else None
            if isinstance(hit, dict) and hit.get("kind") == "video" and hit.get("path"):
                video = Path(hit["path"])
                break
        if video is None:
            return {"ok": False, "why": "这次没有视频文件，跳过画面分析"}
        res = vision.describe_video(str(video), count=int(getattr(config, "VISION_FRAMES", 3)))
        if res.get("ok"):
            res["video"] = video.name
        return res
    except Exception as exc:
        return {"ok": False, "why": "画面分析出错：%s" % exc}


def generate(files: Optional[List[str]] = None, cart: str = "",
             hint: str = "", use_ai: bool = True,
             analyze_video: bool = True) -> Dict[str, Any]:
    """
    生成一套文案。返回 {ok, title, caption, tags, source, note, video_desc}

    会先（可选）让视觉模型看一眼视频画面，再结合素材标签、商品标题、模板风格来写。
    """
    ctx = _media_context(files or [])
    ctx["product_title"] = _cart_title(cart)
    ctx["keywords"] = _keywords_from_names(ctx.get("names") or [])
    ctx["styles"] = _templates_for_style()
    ctx["hint"] = hint

    vision_note = ""
    if analyze_video:
        vr = _analyze_video(list(files or []))
        if vr.get("ok"):
            ctx["video_desc"] = vr["text"]
            vision_note = "已看画面：%s" % vr["text"][:60]
        else:
            vision_note = vr.get("why") or ""

    if use_ai:
        got = _ask_deepseek(ctx, hint)
        if got:
            got["source"] = "ai"
            st = _settings()
            got["model"] = st.get("deepseek_model") or "deepseek-chat"
            got["used"] = {"画面": ctx.get("video_desc") or "",
                           "商品": ctx.get("product_title") or "",
                           "标签": ctx.get("tags") or [],
                           "模板参考": len(ctx.get("styles") or [])}
            got["video_desc"] = ctx.get("video_desc") or ""
            got["vision_note"] = vision_note
            return {"ok": True, **got}

    fb = _fallback(ctx)
    fb["video_desc"] = ctx.get("video_desc") or ""
    fb["vision_note"] = vision_note
    return {"ok": True, **fb}
