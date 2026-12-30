# -*- coding: utf-8 -*-
"""
选品报表 —— 把抓到的一批商品整理成 CSV + 一份可读的汇总。

存在 data/reports/ 下，界面上能直接打开，也能发给别人。
"""

from __future__ import annotations

import csv
import time
from pathlib import Path
from typing import Any, Dict, List

import config


def _dir() -> Path:
    d = config.DATA_DIR / "reports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def product_report(keyword: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    生成选品报表。返回 {ok, csv, rows, summary}

    items 里每项可以带 title/url/price/commission_rate/commission_amount/
    sales/sales_num/tags/files
    """
    rows: List[Dict[str, Any]] = []
    for i, it in enumerate(items, 1):
        files = it.get("files") or []
        rows.append({
            "序号": i,
            "商品标题": (it.get("title") or "").strip(),
            "到手价": it.get("price") or "",
            "佣金率%": it.get("commission_rate") or "",
            "佣金¥": it.get("commission_amount") or "",
            "月销": it.get("sales") or "",
            "月销(数值)": int(it.get("sales_num") or 0),
            "标签": " ".join(it.get("tags") or []),
            "图片": "; ".join(f.get("name", "") for f in files),
            "链接": it.get("url") or "",
        })

    stamp = time.strftime("%Y%m%d_%H%M%S")
    safe = "".join(c for c in (keyword or "选品") if c not in '\\/:*?"<>|')[:20] or "选品"
    csv_path = _dir() / ("选品_%s_%s.csv" % (safe, stamp))
    try:
        with open(csv_path, "w", newline="", encoding="utf-8-sig") as fh:
            if rows:
                w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
                w.writeheader()
                for r in rows:
                    w.writerow(r)
    except Exception:
        csv_path = None

    # 汇总
    def avg(key):
        vals = [float(r[key]) for r in rows if r.get(key) not in ("", None)]
        return round(sum(vals) / len(vals), 2) if vals else 0

    best = max(rows, key=lambda r: float(r.get("佣金率%") or 0), default=None)
    hot = max(rows, key=lambda r: r.get("月销(数值)") or 0, default=None)
    summary = {
        "关键词": keyword,
        "商品数": len(rows),
        "平均佣金率%": avg("佣金率%"),
        "平均到手价": avg("到手价"),
        "最高佣金": (best or {}).get("商品标题", "")[:30],
        "最高佣金率%": (best or {}).get("佣金率%", ""),
        "最热销": (hot or {}).get("商品标题", "")[:30],
        "最热销月销": (hot or {}).get("月销", ""),
    }
    return {"ok": True, "csv": str(csv_path) if csv_path else "",
            "rows": rows, "summary": summary, "count": len(rows)}


def list_reports() -> List[Dict[str, Any]]:
    d = _dir()
    out = []
    for f in sorted(d.glob("*.csv"), key=lambda x: x.stat().st_mtime, reverse=True)[:50]:
        out.append({"name": f.name, "size": f.stat().st_size, "at": f.stat().st_mtime})
    return out
