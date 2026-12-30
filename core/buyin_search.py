# -*- coding: utf-8 -*-
"""百应「精确选品」—— 直接走商品列表接口，而不是点页面。

为什么要单独一个文件
--------------------------------------------------------------------------
老的 `BuyinClient.search()` 是**类目优先 + 抓页面卡片**：
  · 关键词只用来"猜一个三级类目"，并没有真正提交给百应搜索
  · 「销量」排序只在已经抓到的那一小撮里排，不是全量取前 N
  · 售价/销量阈值是抓回来以后在本地过滤（而且选品页根本没传这两个值）

所以用户看到的结果"像随机"。本模块的思路是：
  ① 先从一次真实抓取的**请求体**里学到 material_list 的参数结构
     （data/tmp/api_dump/_last_material_req.json，由 buyin.py 的 P0 取证落盘）
  ② 把关键词 / 售价区间 / 销量下限 / 页码填进去，直接 POST 拿 JSON
  ③ 翻页凑够数量，本地再兜一层价格/销量/销量排序
  ④ 任何一步不成立（没有模板、签名挡住、接口报错）就**明确返回空**，
     由上层降级到老的抓取方式，并如实告诉用户"本次是近似结果"

设计原则：宁可返回空 + 说清楚原因，也不假装精准。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import config

DUMP_DIR = config.DATA_DIR / "tmp" / "api_dump"
LAST_REQ = DUMP_DIR / "_last_material_req.json"
TEMPLATE = config.DATA_DIR / "buyin_api_template.json"

# 语义字段 -> 请求体里可能的键名（按优先级）
FIELD_HINTS: Dict[str, Tuple[str, ...]] = {
    "keyword": ("keyword", "search_key", "search_word", "search_content",
                "query", "kw", "word", "search_text"),
    "price_min": ("price_min", "min_price", "start_price", "low_price",
                  "price_start", "price_low"),
    "price_max": ("price_max", "max_price", "end_price", "high_price",
                  "price_end", "price_high"),
    "price_range": ("price", "price_range", "price_interval", "price_str"),
    "sales_min": ("sale_min", "sales_min", "min_sale", "min_sales",
                  "month_sale_min", "month_sales_min", "sale_low"),
    "sort": ("sort", "sort_by", "sort_type", "sort_field", "order",
             "order_by", "rank_type"),
    "page": ("page", "page_no", "page_num", "page_index", "page_number"),
    "page_size": ("page_size", "pagesize", "limit", "size", "count", "num"),
}

_IGNORE_HEADERS = ("cookie", "content-length", "host", ":authority",
                   "set-cookie", "connection")


# --------------------------------------------------------------------------
# 模板：从一次真实请求里学参数
# --------------------------------------------------------------------------
def _walk_dicts(node: Any, path: Optional[List[str]] = None, depth: int = 0):
    """遍历 JSON，产出 (path, key, value)。只走 dict，深度有限。"""
    if depth > 5:
        return
    path = path or []
    if isinstance(node, dict):
        for k, v in node.items():
            yield path + [k], k, v
            if isinstance(v, (dict, list)):
                for x in _walk_dicts(v, path + [k], depth + 1):
                    yield x
    elif isinstance(node, list):
        for i, v in enumerate(node[:3]):
            if isinstance(v, (dict, list)):
                for x in _walk_dicts(v, path + [str(i)], depth + 1):
                    yield x


def detect_map(body: Any) -> Dict[str, List[str]]:
    """在请求体里找出每个语义字段对应的路径（可能多个，按配置顺序取第一个）。"""
    out: Dict[str, List[str]] = {}
    if not isinstance(body, (dict, list)):
        return out
    flat: Dict[str, List[List[str]]] = {}
    for path, key, val in _walk_dicts(body):
        # 只看标量（字符串/数字）
        if isinstance(val, (dict, list)) or val is None:
            continue
        flat.setdefault(str(key), []).append(path)
    for sem, hints in FIELD_HINTS.items():
        for hint in hints:
            # 先精确匹配键名（不区分大小写）
            for key, paths in flat.items():
                if key.lower() == hint:
                    out[sem] = paths[0]
                    break
            if sem in out:
                break
        if sem in out:
            continue
        # 再模糊匹配（keyword 之类常见前缀）
        for hint in hints:
            for key, paths in flat.items():
                lk = key.lower()
                if hint in lk and (sem != "page" or "page" in lk):
                    out[sem] = paths[0]
                    break
            if sem in out:
                break
    return out


def _get_path(node: Any, path: List[str]) -> Any:
    cur = node
    for p in path:
        if isinstance(cur, dict):
            cur = cur.get(p)
        elif isinstance(cur, list):
            try:
                cur = cur[int(p)]
            except Exception:
                return None
        else:
            return None
    return cur


def _set_path(node: Any, path: List[str], value: Any) -> bool:
    cur = node
    for p in path[:-1]:
        if isinstance(cur, dict):
            cur = cur.get(p)
        elif isinstance(cur, list):
            try:
                cur = cur[int(p)]
            except Exception:
                return False
        else:
            return False
    if not path:
        return False
    last = path[-1]
    if isinstance(cur, dict):
        cur[last] = value
        return True
    if isinstance(cur, list):
        try:
            cur[int(last)] = value
            return True
        except Exception:
            return False
    return False


def build_template_from_dump() -> Dict[str, Any]:
    """把最近一次请求落盘转成模板（含字段路径映射）。"""
    rec = json.loads(LAST_REQ.read_text(encoding="utf-8"))
    body = rec.get("post_json")
    if body is None and (rec.get("post_data") or "").strip():
        try:
            body = json.loads(rec["post_data"])
        except Exception:
            body = None
    fmap = detect_map(body)
    tpl = {
        "url": rec.get("url") or "",
        "method": (rec.get("method") or "POST").upper(),
        "headers": {k: v for k, v in (rec.get("headers") or {}).items()
                    if str(k).lower() not in _IGNORE_HEADERS},
        "body": body,
        "map": fmap,
        "captured_at": time.time(),
        "note": "由一次真实抓取的请求体自动生成；字段路径可能不准，跑一次看日志。",
    }
    return tpl


def save_template(tpl: Dict[str, Any]) -> bool:
    try:
        TEMPLATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = TEMPLATE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(tpl, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(TEMPLATE)
        return True
    except Exception:
        return False


def load_template() -> Optional[Dict[str, Any]]:
    """优先读模板；没有就用最新的请求落盘现做一个（不落盘）。"""
    try:
        if TEMPLATE.is_file():
            doc = json.loads(TEMPLATE.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and doc.get("url"):
                return doc
    except Exception:
        pass
    try:
        if LAST_REQ.is_file():
            return build_template_from_dump()
    except Exception:
        pass
    return None


def ensure_template_from_dump() -> Dict[str, Any]:
    """给「一键采集接口」用：从落盘生成并保存模板，返回结果说明。"""
    if not LAST_REQ.is_file():
        return {"ok": False,
                "error": "还没采到请求体。先点一次抓取（选品车或自动），"
                         "让程序发出一次 material_list 请求。"}
    try:
        tpl = build_template_from_dump()
    except Exception as exc:
        return {"ok": False, "error": "读请求落盘失败：%s" % exc}
    ok = save_template(tpl)
    fmap = tpl.get("map") or {}
    return {
        "ok": bool(ok),
        "url": tpl.get("url"),
        "methods": tpl.get("method"),
        "fields": {k: ".".join(v) for k, v in fmap.items()},
        "has_keyword": bool(fmap.get("keyword")),
        "template": str(TEMPLATE),
    }


# --------------------------------------------------------------------------
# 解析接口返回（和 buyin.py 里 _walk 的口径保持一致）
# --------------------------------------------------------------------------
def _pick_img(info: Dict[str, Any]) -> str:
    for key in ("main_img", "white_img", "cover_img", "img"):
        v = info.get(key)
        if isinstance(v, dict):
            for u in (v.get("url_list") or []):
                if isinstance(u, str) and u.startswith("http"):
                    return u
        elif isinstance(v, str) and v.startswith("http"):
            return v
    return ""


def parse_material_list(body: Any) -> List[Dict[str, Any]]:
    """把 material_list 的返回体解析成商品列表（按接口原始顺序）。"""
    rows: List[Dict[str, Any]] = []
    seen = set()

    def walk(node: Any, depth: int = 0):
        if depth > 9 or node is None:
            return
        if isinstance(node, dict):
            bm = node.get("base_model")
            info = None
            if isinstance(bm, dict) and isinstance(bm.get("product_info"), dict):
                info = bm["product_info"]
            elif "main_img" in node or "detail_url" in node:
                info = node
            if isinstance(info, dict):
                pid = str(node.get("product_id") or info.get("product_id") or "")
                if not pid:
                    m = re.search(r"[?&]id=(\d{8,})",
                                  str(info.get("detail_url") or ""))
                    pid = m.group(1) if m else ""
                if pid and pid not in seen:
                    seen.add(pid)
                    bm2 = bm if isinstance(bm, dict) else {}
                    mk = bm2.get("marketing_info") or {}
                    pd = mk.get("price_desc") or {}
                    pr = pd.get("price") or {}
                    pinfo = bm2.get("promotion_info") or {}
                    ci = pinfo.get("cos_info") or {}
                    cos = ci.get("cos") or {}
                    rec: Dict[str, Any] = {
                        "product_id": pid,
                        "title": str(info.get("name") or "").strip()[:120],
                        "url": str(info.get("detail_url") or ""),
                        "image_url": _pick_img(info),
                    }
                    if info.get("detail_url"):
                        rec["url"] = str(info["detail_url"])
                    # 价格（origin 单位：分）
                    try:
                        if pr.get("origin") is not None:
                            rec["price"] = round(float(pr["origin"]) / 100.0, 2)
                    except Exception:
                        pass
                    # 月销 / 好评率
                    ms = info.get("month_sale")
                    if isinstance(ms, dict) and ms.get("origin") is not None:
                        rec["sales_num"] = float(ms["origin"])
                        rec["sales"] = "月销 %s" % ms["origin"]
                    gr = info.get("good_ratio")
                    if isinstance(gr, dict) and gr.get("origin") is not None:
                        rec["pick_good"] = "%.1f%%" % float(gr["origin"])
                    # 佣金
                    try:
                        fee = cos.get("cos_fee")
                        if isinstance(fee, dict) and fee.get("origin") is not None:
                            rec["commission_amount"] = round(
                                float(fee["origin"]) / 100.0, 2)
                        ratio = cos.get("cos_ratio")
                        if isinstance(ratio, dict) and ratio.get("origin") is not None:
                            rec["commission_rate"] = ratio["origin"]
                        elif isinstance(ratio, (int, float)):
                            rec["commission_rate"] = ratio
                    except Exception:
                        pass
                    # 类目
                    try:
                        cat = info.get("category") or {}
                        names = []
                        for lvl in ("first_category", "second_category",
                                    "third_category"):
                            nm = (cat.get(lvl) or {}).get("category_name")
                            if nm:
                                names.append(str(nm))
                        if names:
                            rec["cats"] = "/".join(names)
                    except Exception:
                        pass
                    # 带货达人数
                    try:
                        cn = pinfo.get("cooper_author_num")
                        if isinstance(cn, dict):
                            cn = cn.get("origin")
                        if cn is not None:
                            rec["pick_creators"] = str(cn)
                    except Exception:
                        pass
                    # 决策页链接（一键成片截图要用）
                    cid = str(node.get("promotion_id") or
                              node.get("commodity_id") or "")
                    if cid.isdigit():
                        rec["commodity_id"] = cid
                        rec["url_pipeline"] = (
                            "https://buyin.jinritemai.com/dashboard/"
                            "merch-picking-library/merch-promoting"
                            "?commodity_id=%s&commodity_location=1" % cid)
                    rows.append(rec)
            for v in node.values():
                walk(v, depth + 1)
        elif isinstance(node, list):
            for v in node[:200]:
                walk(v, depth + 1)

    walk(body)
    return rows


# --------------------------------------------------------------------------
# 组装请求参数 + 检索
# --------------------------------------------------------------------------
def build_payload(tpl: Dict[str, Any], keyword: str, price_min: float = 0,
                  price_max: float = 0, sales_min: float = 0,
                  page: int = 1, page_size: int = 30) -> Dict[str, Any]:
    """按模板复制一份请求体，把能识别的参数填进去。"""
    body = json.loads(json.dumps(tpl.get("body") or {}))
    fmap = tpl.get("map") or {}
    if fmap.get("keyword"):
        _set_path(body, fmap["keyword"], keyword)
    if page and fmap.get("page"):
        try:
            cur = _get_path(body, fmap["page"])
            _set_path(body, fmap["page"],
                      (int(cur) if isinstance(cur, int) else int(page or 1)))
        except Exception:
            _set_path(body, fmap["page"], int(page or 1))
    if page_size and fmap.get("page_size"):
        _set_path(body, fmap["page_size"], int(page_size))
    if price_min and fmap.get("price_min"):
        _set_path(body, fmap["price_min"], float(price_min))
    if price_max and fmap.get("price_max"):
        _set_path(body, fmap["price_max"], float(price_max))
    if (price_min or price_max) and fmap.get("price_range") and not fmap.get("price_min"):
        _set_path(body, fmap["price_range"],
                  "%s,%s" % (int(price_min or 0), int(price_max or 0)))
    if sales_min and fmap.get("sales_min"):
        _set_path(body, fmap["sales_min"], float(sales_min))
    return body


def _fmt_fields(tpl: Dict[str, Any]) -> str:
    fmap = tpl.get("map") or {}
    if not fmap:
        return "（没识别到任何参数）"
    return "、".join("%s=%s" % (k, ".".join(v)) for k, v in fmap.items())


async def ui_search(client, keyword: str, count: int = 20,
                    price_min: float = 0, price_max: float = 0,
                    sales_min: float = 0,
                    log=None, cancel=None) -> Dict[str, Any]:
    """
    **真在页面上搜，但只等接口、不等页面渲染。**

    2026-11-17 抓包实测：
      · 关键词搜索是 POST /pc/selection/common/material_list，
        body = {"scene":"PCSquareSearch","size":30,"search_text":"女装",
                "cursor":0,"extra":{...},"filters":{}}
      · 接口本身很快；用户遇到的"超时"是等页面渲染。
      · **必须把响应和请求对上**：页面上还有一条"推荐流"（search_text=""），
        它也会返回 30 个商品；如果不看请求体，就会把推荐流当成搜索结果
        （用户看到的"搜女装出来咸鸭蛋"就是这么来的）。
      · 搜索接口被风控时会回 code=11001「当前网络不稳定」，这时页面
        显示的还是推荐流 —— 必须明确报错，不能当成功。
      · 售价/月销筛选是页面上的下拉：选中后 body.filters 变成
        {"Price": {"value": ["R:30,50"]},
         "alliance_sales_30d": {"value": ["R:500,-"]}}，由服务端筛。

    所以这里：输入关键词 → 点搜索 → **只认 search_text 匹配的响应** →
    按需点服务端筛选 / 销量排序 → 尝试滚动加载更多 → 本地兜底筛 + 排序。
    """
    import asyncio as _a

    async def _log(msg):
        if log:
            try:
                await log(msg)
            except Exception:
                pass

    page = client.page
    want = max(1, int(count or 20))
    kw = (keyword or "").strip()
    state = {"list": [], "ser": 0, "err": "", "err_code": "",
             "cursors": set(), "at": 0.0}

    async def _on_resp(resp):
        try:
            if "material_list" not in (resp.url or ""):
                return
            payload = {}
            try:
                payload = json.loads(resp.request.post_data or "{}")
            except Exception:
                payload = {}
            # ★ 只认"这次的搜索词"发出的请求（推荐流的 search_text 是空）
            if str(payload.get("search_text") or "").strip() != kw:
                return
            body = await resp.json()
            code = body.get("code")
            if code not in (0, "0", None):
                state["err"] = str(body.get("msg") or "")
                state["err_code"] = str(code)
                return
            rows = parse_material_list(body)
            try:
                cur = int(payload.get("cursor") or 0)
            except Exception:
                cur = 0
            state["cursors"].add(cur)
            if rows:
                if cur > 0:
                    seen = {str(x.get("product_id")): x for x in state["list"]}
                    for r in rows:
                        seen[str(r.get("product_id"))] = r
                    state["list"] = list(seen.values())
                else:
                    state["list"] = rows
            state["ser"] += 1
            state["at"] = time.time()
        except Exception:
            pass

    try:
        page.on("response", lambda r: _a.ensure_future(_on_resp(r)))
    except Exception:
        return {"ok": False, "items": [], "reason": "挂响应监听失败"}

    async def _wait_change(prev_ser: int, seconds: float) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if cancel is not None and getattr(cancel, "is_set", lambda: False)():
                return False
            if state["err"]:
                return False
            if state["ser"] > prev_ser:
                return True
            await _a.sleep(0.4)
        return False

    # ---- ① 找搜索框 ----
    box = None
    try:
        from core.buyin import _first_visible
        box = await _first_visible(page, config.BUYIN_SEARCH_INPUT_SELECTORS, 5)
        if box is None:
            box = await client._open_search_panel()
    except Exception:
        box = None
    if box is None:
        return {"ok": False, "items": [], "reason": "没找到搜索框"}

    # ---- ② 提交搜索（只等接口，不等渲染） ----
    prev_ser = state["ser"]
    try:
        await client._fill_and_submit(box, kw)
    except Exception as exc:
        return {"ok": False, "items": [],
                "reason": "提交搜索失败：%s" % str(exc)[:80]}
    await _log("已提交搜索：%s（只认 search_text 匹配的响应）" % kw[:40])

    got = await _wait_change(prev_ser, 22)
    if not got and not state["err"]:
        # 补一次（有时候按钮点偏/弹层挡着）
        await _log("搜索接口没回，补点一次…")
        prev_ser = state["ser"]
        try:
            box2 = await _first_visible(page, config.BUYIN_SEARCH_INPUT_SELECTORS, 3)
            if box2 is not None:
                await box2.click()
                await box2.fill(kw)
                await page.keyboard.press("Enter")
        except Exception:
            pass
        got = await _wait_change(prev_ser, 15)

    if state["err"]:
        _m = ("百应返回「%s」（搜索接口 code %s）—— 通常是风控/网络，"
              "过 1~2 分钟再试；这段时间页面上的商品是推荐流，不是搜索结果"
              % (state["err"] or "未知错误", state["err_code"]))
        await _log("❌ " + _m)
        return {"ok": False, "items": [], "reason": _m}
    if not got or not state["list"]:
        return {"ok": False, "items": [],
                "reason": "关键词搜索没有返回商品（接口没回数据，可能被风控）"}
    await _log("✅ 搜索接口返回 %d 个商品（已确认是关键词结果）" % len(state["list"]))

    # ---- ③ 服务端筛选（能对上的档位才用，对不上就本地筛） ----
    server_notes = []

    async def _click_filter_row(label: str) -> bool:
        try:
            return bool(await page.evaluate("""(label) => {
              const vis=(el)=>{const r=el.getBoundingClientRect();
                const s=getComputedStyle(el);
                return r.width>2&&r.height>2&&s.visibility!=='hidden'&&
                       s.display!=='none'&&r.top>=0&&r.top<900;};
              const els=[...document.querySelectorAll('.combine-select-content')].filter(vis);
              for (const el of els) {
                if ((el.innerText||'').trim() === label) { el.click(); return true; }
              }
              return false;
            }""", label))
        except Exception:
            return False

    async def _click_option(label: str) -> bool:
        try:
            return bool(await page.evaluate("""(label) => {
              const vis=(el)=>{const r=el.getBoundingClientRect();
                const s=getComputedStyle(el);
                return r.width>2&&r.height>2&&s.visibility!=='hidden'&&
                       s.display!=='none';};
              const opts=[...document.querySelectorAll('.aurora-select-item-option')].filter(vis);
              for (const el of opts) {
                if ((el.innerText||'').trim() === label) { el.click(); return true; }
              }
              return false;
            }""", label))
        except Exception:
            return False

    async def _apply_filter(row_label: str, opt_label: str) -> bool:
        if not await _click_filter_row(row_label):
            return False
        await _a.sleep(0.8)
        prev = state["ser"]
        if not await _click_option(opt_label):
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
            return False
        ok = await _wait_change(prev, 10)
        if state["err"]:
            await _log("  ⚠ 服务端筛选「%s %s」被风控：%s"
                       % (row_label, opt_label, state["err"]))
            return False
        return ok

    # 售价：只有正好等于百应固定档位才用（固定档位是 0-10/10-30/.../≥500）
    try:
        _pmin = int(float(price_min or 0))
        _pmax = int(float(price_max or 0))
    except Exception:
        _pmin = _pmax = 0
    _PRICE = [
        (0, 10, "￥0-￥10"), (10, 30, "￥10-￥30"), (30, 50, "￥30-￥50"),
        (50, 100, "￥50-￥100"), (100, 500, "￥100-￥500"), (500, 0, "≥￥500"),
    ]
    _price_opt = ""
    for a, b, label in _PRICE:
        if b:
            if _pmin == a and _pmax == b:
                _price_opt = label
                break
        else:
            if _pmin == a and _pmax >= 500:
                _price_opt = label
                break
    if _price_opt:
        if await _apply_filter("售价区间", _price_opt):
            server_notes.append("售价 %s" % _price_opt)
            await _log("  服务端筛选：售价 %s（接口已重查）" % _price_opt)
    elif _pmin or _pmax:
        await _log("  ⚠ 售价 %s~%s 不是百应固定档位，只做本地筛选"
                   % (_pmin or 0, _pmax or "不限"))

    # 月销：取不大于目标值的最大档（比如 3000 → ≥1000，再本地按 ≥3000 精确筛）
    _SALES = [(500, "≥500"), (1000, "≥1000"), (5000, "≥5000"),
              (10000, "≥1w"), (50000, "≥5w"), (100000, "≥10w"),
              (500000, "≥50w"), (1000000, "≥100w")]
    _sales_opt = ""
    _sales_floor = 0
    if sales_min:
        for val, label in _SALES:
            if val <= sales_min:
                _sales_floor, _sales_opt = val, label
    if _sales_opt:
        if await _apply_filter("月销", _sales_opt):
            server_notes.append("月销 %s" % _sales_opt)
            await _log("  服务端筛选：月销 %s（之后本地再按 ≥%g 精确筛）"
                       % (_sales_opt, sales_min))

    # ---- ④ 销量排序（服务端） ----
    prev = state["ser"]
    try:
        clicked_sort = bool(await page.evaluate("""() => {
          const vis=(el)=>{const r=el.getBoundingClientRect();
            const s=getComputedStyle(el);
            return r.width>2&&r.height>2&&s.visibility!=='hidden'&&s.display!=='none';};
          const boxes=[...document.querySelectorAll('[class*="sort"]')].filter(vis);
          for (const box of boxes) {
            const btns=[...box.querySelectorAll('button,div,span')].filter(vis);
            for (const b of btns) {
              if ((b.innerText||'').trim() === '销量') { b.click(); return true; }
            }
          }
          return false;
        }"""))
    except Exception:
        clicked_sort = False
    if clicked_sort:
        if await _wait_change(prev, 8):
            await _log("  已点「销量」排序，接口已按销量重查")
        else:
            await _log("  点了销量排序，但接口没重查（用本地销量排兜底）")

    # ---- ⑤ 尝试滚动加载更多（页面自己发 cursor>0 的请求） ----
    for _ in range(3):
        if len(state["list"]) >= want:
            break
        prev = state["ser"]
        try:
            await page.evaluate("""() => {
              let best=null;
              document.querySelectorAll('div,section,main').forEach((el)=>{
                const s=getComputedStyle(el);
                if((s.overflowY==='auto'||s.overflowY==='scroll') &&
                   el.scrollHeight>el.clientHeight+40){
                  if(!best||el.scrollHeight>best.scrollHeight) best=el;
                }
              });
              if(best){best.scrollTop=best.scrollHeight;
                best.dispatchEvent(new Event('scroll',{bubbles:true}));}
            }""")
        except Exception:
            pass
        await _a.sleep(2.0)
        if state["ser"] == prev:
            break
    if len(state["cursors"]) > 1:
        await _log("  翻页：加载到 cursor=%s" % sorted(state["cursors"]))
    elif want > 30:
        await _log("  ⚠ 页面没有继续加载（目前只有 %d 个，接口一页 30 个）"
                   % len(state["list"]))

    # ---- ⑥ 本地兜底筛选 + 排序 ----
    items = list(state["list"])
    before = len(items)
    cond = []
    if price_min and price_max:
        cond.append("售价 %g~%g 元" % (price_min, price_max))
    elif price_min:
        cond.append("售价 ≥%g 元" % price_min)
    elif price_max:
        cond.append("售价 ≤%g 元" % price_max)
    if sales_min:
        cond.append("月销 ≥%g" % sales_min)
    ftxt = "；".join(cond)
    if price_min and price_max and float(price_min) > float(price_max):
        return {"ok": False, "items": [], "filtered_empty": True,
                "scanned": before,
                "reason": "售价最低 %g 比最高 %g 还大 —— 条件写反了"
                          % (price_min, price_max)}
    if price_min:
        items = [x for x in items if float(x.get("price") or 0) >= float(price_min)]
    if price_max:
        items = [x for x in items if 0 < float(x.get("price") or 0) <= float(price_max)]
    if sales_min:
        items = [x for x in items if float(x.get("sales_num") or 0) >= float(sales_min)]
    if len(items) != before:
        await _log("  本地精确筛掉 %d 个，剩 %d 个" % (before - len(items), len(items)))
    items = [x for x in items if (x.get("title") or "").strip()]
    items.sort(key=lambda x: -(float(x.get("sales_num") or 0)))
    got = items[:want]
    if 0 < len(got) < want:
        await _log("⚠ 符合条件的只有 %d 个（要 %d 个）" % (len(got), want))
    if not got:
        return {"ok": False, "items": [], "filtered_empty": True,
                "scanned": before,
                "reason": "搜索到 %d 个商品，但按「%s」筛完是 0 个；"
                          "把价格/月销放宽或清空再抓" % (before, ftxt or "你的条件")}
    return {"ok": True, "items": got, "total": len(items),
            "reason": "", "mode": "ui", "sort": "sales",
            "scanned": before, "filters_text": ftxt,
            "server_filters": server_notes,
            "pages": len(state["cursors"])}


async def precise_search(client, keyword: str, count: int = 20,
                         price_min: float = 0, price_max: float = 0,
                         sales_min: float = 0,
                         log=None, cancel=None) -> Dict[str, Any]:
    """
    走接口做精确检索。返回：
      {ok, items, reason, fields, pages, total}

    ok=False 时 items=[]，reason 说明为什么（给上层决定降级还是报错）。

    ★ 2026-11-17 抓包结论：百应的 material_list 带 a_bogus 签名，
      从外部（context.request / 页面 fetch）重放都会被判"环境风险"，
      所以**真正的精确搜索只能由页面自己发** → 这里直接转 ui_search。
      保留这个函数名，是为了上层（工作台）不用改调用方式。
    """
    return await ui_search(client, keyword, count=count,
                           price_min=price_min, price_max=price_max,
                           sales_min=sales_min, log=log, cancel=cancel)
