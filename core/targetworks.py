# -*- coding: utf-8 -*-
"""从某个抖音号主页收集「最新作品」的链接（供选品车取音频用）"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List


async def collect_work_links(page, limit: int = 30, log=None) -> List[Dict[str, Any]]:
    """
    在当前**目标主页**上收集作品链接（从新到旧）。

    只用 DOM 里现成的 a[href*="/video/"]，不点开、不播放，快且稳。
    """
    say = log or (lambda m: None)
    out: List[Dict[str, Any]] = []
    seen = set()
    for _ in range(6):
        try:
            rows = await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                  const items = [];
                  document.querySelectorAll('a[href*="/video/"]').forEach((a) => {
                    const href = a.getAttribute('href') || '';
                    const m = href.match(/\\/video\\/(\\d{6,})/);
                    if (!m) return;
                    items.push({
                      id: m[1],
                      url: href.startsWith('http') ? href
                            : ('https://www.douyin.com' + href),
                      desc: norm(a.getAttribute('aria-label') || a.innerText || '').slice(0, 60),
                    });
                  });
                  return items;
                }""" )
        except Exception:
            rows = []
        for r in rows or []:
            vid = str(r.get("id") or "")
            if not vid or vid in seen:
                continue
            seen.add(vid)
            out.append(r)
        if len(out) >= limit:
            break
        # 往下滚一点，触发懒加载
        try:
            await page.mouse.wheel(0, 900)
            await asyncio.sleep(1.2)
        except Exception:
            break
    say("  目标号主页收集到 %d 个作品链接" % len(out))
    return out[:limit]
