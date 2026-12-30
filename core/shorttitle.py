# -*- coding: utf-8 -*-
"""
商品短标题生成 —— 抖音「编辑商品」弹窗里要求填一个 **10 个字以内**的短标题。

优先用 DeepSeek 生成（能抓住卖点），没配 Key 或调用失败就退回本地截取，
保证这一步永远不会卡住发布流程。
"""

from __future__ import annotations

import json
import re
import urllib.request
from typing import Any, Dict, Optional

MAX_LEN = 10

# 要在短标题里去掉的噪声：括号标签、促销词、emoji、空格
_NOISE = [
    (re.compile(r"[【\[（(][^】\]）)]*[】\]）)]"), ""),   # 【加绒套装】之类
    (re.compile(r"[\u2700-\u27bf\U0001F300-\U0001FAFF]"), ""),  # emoji
    (re.compile(r"(包邮|现货|正品|特价|清仓|爆款|新品|2025|2026|2024)"), ""),
    (re.compile(r"[\s]+"), ""),
]


def _clean(text: str) -> str:
    out = text or ""
    for pat, rep in _NOISE:
        out = pat.sub(rep, out)
    return out.strip()


# 抓重点用的词库：先删"不表达商品是什么"的词，再按优先级拼
_NOISE_PATTERNS = [
    r"20\d{2}\s*年?",                 # 2024 2025 2026
    r"[大超]?爆[款卖]", r"热[销卖]", r"网红", r"同款", r"明星同款",
    r"新[款品]", r"上[市新]", r"当季", r"四季", r"春秋季?",
    r"专柜", r"正品", r"官方", r"旗舰", r"工厂", r"批发", r"直销",
    r"限时", r"特价", r"包邮", r"秒杀", r"清仓", r"折扣",
    r"[男女]士?装?",                    # 男装/女装/男士/女士（人群，不是品类）
    r"学生", r"青年", r"中年", r"妈妈", r"爸爸",
    r"(?:加厚|加绒|保暖|加肥)",
    r"的", r"[，,。.、/\\|｜\-—_]+$",
]

# 品类词：出现在名字里就一定要留下（这是"这是什么东西"的核心）
_CATEGORY_WORDS = (
    "棉服", "羽绒服", "大衣", "风衣", "夹克", "卫衣", "毛衣", "针织衫",
    "衬衫", "T恤", "t恤", "马甲", "套装", "半身裙", "连衣裙", "长裙",
    "牛仔裤", "阔腿裤", "休闲裤", "运动裤", "短裤", "打底裤", "裤子",
    "西装", "外套", "开衫", "背心", "吊带", "裙", "裤", "鞋", "靴",
    "包", "帽", "围巾", "手套", "袜", "保温杯", "水杯",
    "杯", "壶", "锅", "碗", "盘", "刀具", "收纳",
    "耳环", "项链", "手链", "戒指", "发夹", "腰带",
)

# 风格/特征词：位置够就带上
_STYLE_WORDS = (
    "韩版", "日系", "法式", "复古", "港风", "甜酷", "温柔", "气质",
    "宽松", "修身", "显瘦", "加厚", "加绒", "轻薄", "高腰", "直筒",
    "连帽", "立领", "翻领", "圆领", "V领", "拼色", "纯色", "碎花",
)


def _clean_all(long_title: str) -> str:
    out = _clean(long_title)
    for pat in _NOISE_PATTERNS:
        try:
            out = re.sub(pat, "", out, flags=re.I)
        except Exception:
            pass
    return out.strip(" ，,。.、-—_")


def local_short_title(long_title: str, max_len: int = MAX_LEN) -> str:
    """
    本地兜底：**不是简单截前 N 个字**，而是按规则"精简概括"。

    用户要求（原话）：「不是前十个字，是根据商品的名称来精简概括成
    十个字以内能表达该商品名称的标题」。

    做法：
      ① 删掉不表达"这是什么商品"的词（年份/爆款/包邮/人群/加厚…）
      ② 找出**品类词**（棉服/裤/裙/外套…）—— 这是必须留住的
      ③ 品类词前面的风格词（韩版/宽松/连帽…）按 max_len 余量带上
      ④ 拼成 "风格 + 品类"，超长就优先砍风格词
    """
    raw = _clean_all(long_title)
    if not raw:
        return "好物推荐"

    # ② 找品类词（取最长匹配，避免"裤"抢了"牛仔裤"）
    cat = ""
    cat_pos = -1
    for w in sorted(_CATEGORY_WORDS, key=len, reverse=True):
        i = raw.find(w)
        if i >= 0:
            # 品类词前面可能还有修饰（"连帽棉服" -> 用"棉服"）
            cat, cat_pos = w, i
            break

    if not cat:
        # 没识别出品类：退回"去掉噪声后取前面，但优先保住开头"
        return raw[:max_len]

    # ③ 品类词前面一段里的风格词
    prefix = raw[:cat_pos]
    picked = ""
    for w in _STYLE_WORDS:
        if w in prefix and w not in picked:
            if len(picked) + len(w) + len(cat) <= max_len:
                picked += w
    # 品类词前面紧邻的 2~4 个字（经常是具体描述，如"针织开衫"）
    tail_prefix = prefix[-4:] if prefix else ""
    out = ""
    for ch in tail_prefix:
        if len(out) + len(tail_prefix) + len(cat) <= max_len and ch not in picked:
            out += ch
    cand = (picked + out + cat) if (picked or out) else cat
    cand = cand[:max_len]
    # ④ 还太长就先砍风格词
    if len(cand) > max_len:
        cand = (cat)[:max_len]
    return cand or raw[:max_len]


def ai_short_title(long_title: str, settings: Optional[Dict[str, Any]] = None,
                   max_len: int = MAX_LEN) -> str:
    """
    让 DeepSeek 根据商品原标题写一个 max_len 字以内的短标题。

    失败（没 Key / 网络不通 / 返回太长）就退回 local_short_title。
    """
    fallback = local_short_title(long_title, max_len)
    if not long_title or not long_title.strip():
        return fallback

    if settings is None:
        try:
            from core import store

            settings = store.load_settings()
        except Exception:
            settings = {}

    key = (settings or {}).get("deepseek_api_key") or ""
    if not key:
        return fallback

    base = ((settings or {}).get("deepseek_base_url") or "https://api.deepseek.com").rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    model = (settings or {}).get("deepseek_model") or "deepseek-chat"

    prompt = (
        "给这个抖音商品写一个吸引人的短标题，要求：\n"
        "1) 严格不超过 %d 个汉字（含数字，标点也算一个字符）\n"
        "2) 突出卖点或人群，像真人写的小红书标题，不要书名号、不要 emoji\n"
        "3) 只输出标题本身，不要引号、不要解释\n\n"
        "商品原标题：%s" % (max_len, long_title.strip()[:120])
    )
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": "你是电商运营，擅长写短小精悍的商品标题。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.7,
        "max_tokens": 40,
    }
    try:
        req = urllib.request.Request(
            base + "/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        text = text.strip().strip("""'"“”‘’《》""").split("\n")[0].strip()
        text = _clean(text)
        if not text:
            return fallback
        if len(text) > max_len:
            text = text[:max_len]
        return text
    except Exception:
        return fallback
