# -*- coding: utf-8 -*-
"""
选品判断规则 —— 完全按教程来。

教程原文（1 选品篇）：
    一看曲线，二看销量，三看下单频率

    1、没有曲线，销量 0-50，先不考虑
    2、没有曲线，销量 50-100，观察下单频率，当预报品考虑
    3、没有曲线，销量 100-500，下单频率几分钟甚至按秒的，可以跟
    4、没有曲线，销量大于 500，立马跟
    5、有曲线，曲线往下走，不跟

    （以上销量、下单频率举例不够严谨，最终要各项数据结合来看）

总结：
    1、曲线直线上升，出单频率高，就是大爆品（竞争大）！
    2、出单频率高，没有曲线，或者曲线向下而出单频率高，曲线向上，
       带货达人少的！（预爆品）可冲！

教程还专门圈了要看：销量、已售、带货人数、好评率、
带货数据（浏览量 / 出单达人数 / 下单转化率）、曲线图。
"""

from typing import Any, Dict

# 结论（越靠前越推荐）
TAGS = {
    "follow_now": "★★★ 立马跟",
    "follow": "★★ 可以跟",
    "pre_hot": "★ 预爆品·可冲",
    "watch": "观察",
    "hot_fierce": "大爆品·竞争大",
    "skip_curve_down": "✗ 不跟（曲线向下）",
    "skip_low": "✗ 不考虑（销量太低）",
    "unknown": "数据不足",
}


def _num(v: Any) -> float:
    """把 '1.2万' / '3,206' / '15%' / '2.5%~5%' 这类文本转成数字。"""
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip().replace(",", "").replace("，", "")
    if not t:
        return 0.0
    mult = 1.0
    if "亿" in t:
        mult = 1e8
    elif "万" in t:
        mult = 1e4
    # 区间（2.5%~5%）取**上限** —— 出单频率往高算，宁可多看几个
    import re as _re

    nums = _re.findall(r"\d+(?:\.\d+)?", t)
    if not nums:
        return 0.0
    try:
        val = float(nums[-1]) if len(nums) > 1 else float(nums[0])
    except Exception:
        return 0.0
    return val * mult


def judge(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    按教程给一个商品下结论。

    data 里可能有这些键（都尽量填，缺的当 0）：
        sales          销量
        creators       带货人数
        views          浏览量
        order_creators 出单达人数
        conv_rate      下单转化率（%）
        curve          曲线走向：'up' / 'down' / 'flat' / '' (没有/不知道)
        good_rate      好评率
        commission_rate 佣金率

    返回 {tag, key, why, score}
        tag  给人看的标签
        key  机器用的键
        why  一句人话说明
        score 0~100（越大越推荐）
    """
    d = data or {}
    sales = _num(d.get("sales"))
    creators = _num(d.get("creators"))
    views = _num(d.get("views"))
    order_creators = _num(d.get("order_creators"))
    conv = _num(d.get("conv_rate"))
    curve = str(d.get("curve") or "").strip().lower()

    # ---------- 先算"出单频率" ----------
    # 教程里的"下单频率"是看视频里多久出一单；百应页面上没有这个字段，
    # 这里用 下单转化率 + 出单达人数 来近似：
    #   转化率高 或 出单达人多 -> 出单频率高
    fast = False
    fast_why = ""
    if conv >= 5:
        fast = True
        fast_why = "下单转化率 %.1f%%（偏高）" % conv
    elif conv >= 2.5 and order_creators >= 10:
        fast = True
        fast_why = "转化率 %.1f%% + 出单达人 %d 个" % (conv, order_creators)
    elif order_creators >= 30:
        fast = True
        fast_why = "出单达人 %d 个（很多）" % order_creators

    # ---------- 按教程的 5 条 + 总结 ----------
    if not sales and not creators and not views:
        return {"key": "unknown", "tag": TAGS["unknown"], "score": 0,
                "why": "页面上没读到销量/带货人数，判断不了"}

    # 有曲线且往下 -> 不跟
    if curve == "down":
        return {"key": "skip_curve_down", "tag": TAGS["skip_curve_down"], "score": 10,
                "why": "有曲线但往下走，教程说这种不跟"}

    # 曲线直线上升 + 出单频率高 -> 大爆品
    if curve == "up" and fast:
        return {"key": "hot_fierce", "tag": TAGS["hot_fierce"], "score": 55,
                "why": "曲线往上 + %s —— 大爆品，但竞争大" % (fast_why or "出单快")}

    # 没有曲线（或不知道）
    if curve != "up":
        if sales < 50:
            return {"key": "skip_low", "tag": TAGS["skip_low"], "score": 5,
                    "why": "没有曲线、销量只有 %.0f，教程说先不考虑" % sales}
        if sales < 100:
            return {"key": "watch", "tag": TAGS["watch"], "score": 40,
                    "why": "没有曲线、销量 %.0f（50~100），当预爆品观察" % sales}
        if sales <= 500:
            if fast:
                return {"key": "follow", "tag": TAGS["follow"], "score": 80,
                        "why": "没有曲线、销量 %.0f（100~500）+ %s，可以跟"
                               % (sales, fast_why)}
            return {"key": "watch", "tag": TAGS["watch"], "score": 45,
                    "why": "没有曲线、销量 %.0f（100~500），但看不出出单快，先观察"
                           % sales}
        # > 500
        # 教程：没曲线 + 销量 > 500 -> 立马跟；
        # 但总结第 2 条又说"带货达人少的才是预爆品可冲"，
        # 而总结第 1 条说"曲线上升、出单频率高 = 大爆品（竞争大）"。
        # 所以这里按**带货人数**细分：
        #   达人很少  -> 预爆品（没人做，可冲）
        #   达人很多  -> 已经打起来了，竞争大
        if creators and creators <= 20:
            return {"key": "pre_hot", "tag": TAGS["pre_hot"], "score": 95,
                    "why": "没有曲线、销量 %.0f 已过 500，而带货人数只有 %.0f —— "
                           "预爆品，可冲" % (sales, creators)}
        if creators and creators > 200:
            return {"key": "hot_fierce", "tag": TAGS["hot_fierce"], "score": 45,
                    "why": "没有曲线、销量 %.0f（>500），但带货人数已有 %.0f —— "
                           "竞争已经很激烈了" % (sales, creators)}
        return {"key": "follow_now", "tag": TAGS["follow_now"], "score": 88,
                "why": "没有曲线、销量 %.0f（>500），带货人数 %.0f 还没打起来"
                       % (sales, creators)}

    # 曲线往上但出单不快
    return {"key": "watch", "tag": TAGS["watch"], "score": 50,
            "why": "曲线往上，但看不出出单快，先观察"}


def sort_key(item: Dict[str, Any]):
    """列表排序用：分数高的在前。"""
    try:
        return -int((item or {}).get("pick_score") or 0)
    except Exception:
        return 0
