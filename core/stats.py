# -*- coding: utf-8 -*-
"""
第 7 项：数据回收报表。

发布之后过一阵子，回创作者中心的数据中心把「播放 / 点赞 / 评论 / 涨粉」抓回来，
按**账号**和**内容类型**汇总，回答"哪个号 / 哪类内容表现好"，
反过来指导选品和文案。

⚠ 抖音创作者中心的数据页面 DOM 没有在真实登录态下验证过，
   所以这里所有选择器都在 config.STATS_* 里，抓不到会明确报错并保留现场截图，
   把日志发我就能按实际情况改。

数据存在 data/stats.json，每次抓取追加一条快照（带时间），所以能看到趋势。
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import config
from core import jsonstore

_find_visible = None


def _path():
    config.ensure_dirs()
    return config.DATA_DIR / "stats.json"


def load_snapshots() -> List[Dict[str, Any]]:
    data = jsonstore.read_json(_path(), {"snapshots": []})
    if isinstance(data, dict):
        return data.get("snapshots") or []
    return []


def save_snapshot(snap: Dict[str, Any]) -> None:
    def _mut(cur):
        if not isinstance(cur, dict):
            cur = {"snapshots": []}
        cur.setdefault("snapshots", []).append(snap)
        cur["snapshots"] = cur["snapshots"][-500:]      # 别无限涨
        return cur

    jsonstore.update_json(_path(), _mut, {"snapshots": []})


def parse_count(text: str) -> float:
    """把「1.2万」「3,456」「10万+」解析成数字。"""
    import re

    t = (text or "").strip().replace(",", "").replace("+", "")
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(万|w|W|亿)?", t)
    if not m:
        return 0.0
    n = float(m.group(1))
    unit = m.group(2)
    if unit == "万" or unit in ("w", "W"):
        n *= 10000
    elif unit == "亿":
        n *= 100000000
    return n


async def collect_account(client, account: Dict[str, Any], cancel=None) -> Dict[str, Any]:
    """
    抓一个账号的数据中心概览。

    返回 {ok, account_id, nickname, metrics:{...}, error}
    """
    from core.buyin import _first_visible, _has_any

    out: Dict[str, Any] = {"ok": False, "account_id": account.get("id"),
                           "nickname": account.get("display_name"), "metrics": {}}
    page = client.page
    try:
        await client.log("打开创作者中心数据中心…")
        await page.goto(config.STATS_URL, wait_until="domcontentloaded", timeout=60_000)
        await asyncio_sleep(3.5)

        if await _has_any(page, config.STATS_LOGIN_MARKERS, 1.5):
            out["error"] = "登录态失效，需要重新登录"
            return out

        metrics: Dict[str, Any] = {}
        for name, sels in config.STATS_METRIC_SELECTORS.items():
            for sel in sels:
                try:
                    loc = page.locator(sel).first
                    if await loc.count() == 0:
                        continue
                    txt = " ".join((await loc.inner_text()).split())
                    if txt:
                        metrics[name] = {"text": txt[:40], "num": parse_count(txt)}
                        break
                except Exception:
                    continue

        if not metrics:
            out["error"] = ("没抓到任何指标。可能数据中心改版了 —— "
                            "请在界面上点「导出诊断包」发我，我按实际 DOM 改选择器。")
            return out

        out["metrics"] = metrics
        out["ok"] = True
        return out
    except Exception as exc:
        out["error"] = str(exc)
        return out


async def asyncio_sleep(sec: float) -> None:
    import asyncio

    await asyncio.sleep(sec)


def report() -> Dict[str, Any]:
    """
    把历史快照汇总成报表：每个账号最新一次的数据 + 趋势。
    """
    snaps = load_snapshots()
    by_acc: Dict[str, List[Dict[str, Any]]] = {}
    for s in snaps:
        by_acc.setdefault(str(s.get("account_id")), []).append(s)

    rows = []
    for aid, items in by_acc.items():
        items = sorted(items, key=lambda x: x.get("at") or 0)
        latest = items[-1]
        m = latest.get("metrics") or {}
        row = {
            "account_id": aid,
            "nickname": latest.get("nickname"),
            "at": latest.get("at"),
            "抓取次数": len(items),
        }
        for k, v in m.items():
            row[k] = v.get("num") if isinstance(v, dict) else v
        # 趋势：和上一次比
        if len(items) >= 2:
            prev = items[-2].get("metrics") or {}
            for k, v in m.items():
                pv = prev.get(k)
                if isinstance(v, dict) and isinstance(pv, dict):
                    d = (v.get("num") or 0) - (pv.get("num") or 0)
                    row["%s_变化" % k] = round(d, 1)
        rows.append(row)

    rows.sort(key=lambda r: r.get("at") or 0, reverse=True)
    return {"ok": True, "count": len(rows), "rows": rows,
            "snapshots": len(snaps),
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S") if snaps else ""}
