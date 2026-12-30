# -*- coding: utf-8 -*-
"""
抖音多账号自动发布 —— Web 服务入口。

在 VSCode 里直接运行本文件即可（也可以按 F5，用 .vscode/launch.json）。
启动后浏览器打开 http://127.0.0.1:5000
"""

from __future__ import annotations

import atexit
import json
import os
import sys
import time
import uuid
from pathlib import Path

# 保证以 "python app.py" 或 VSCode F5 无论从哪个工作目录启动都能 import 到 config
sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from flask import Flask, jsonify, request, send_file, send_from_directory  # noqa: E402
    from werkzeug.utils import secure_filename  # noqa: E402
except ModuleNotFoundError as exc:  # 依赖没装 / VSCode 选错了解释器
    sys.stderr.write(
        "\n"
        + "=" * 68 + "\n"
        " 启动失败：缺少依赖 [%s]\n"
        " 当前 Python 解释器：\n"
        "   %s\n"
        "\n"
        " 解决办法（任选其一）：\n"
        "   1) 在本项目目录执行（推荐，会自动创建 .venv）：\n"
        "        双击 start.bat\n"
        "      或手动：\n"
        "        python -m venv .venv\n"
        "        .venv\\Scripts\\python.exe -m pip install -r requirements.txt\n"
        "        .venv\\Scripts\\python.exe app.py\n"
        "   2) 用系统 Python 3.12 装依赖：\n"
        "        py -3.12 -m pip install -r requirements.txt\n"
        "\n"
        " ⚠ VSCode：Ctrl+Shift+P -> “Python: 选择解释器”，\n"
        "   要选本项目 .venv\\Scripts\\python.exe。\n"
        "   （例如 uv 托管的 Python 3.14 是只读环境，装不了包）\n"
        % (exc.name, sys.executable)
        + "=" * 68 + "\n"
    )
    raise SystemExit(1)

import config  # noqa: E402
from core import store  # noqa: E402
from core import media  # noqa: E402
from core.agent import Agent, AgentError  # noqa: E402
from core.browser import BrowserManager  # noqa: E402
from core.jobs import JobManager  # noqa: E402
from core.musicutil import norm_music
from core import doubaoquota  # noqa: E402
from core.runner import RUNNER  # noqa: E402
from core.video_gen import VideoService, find_ffmpeg  # noqa: E402
import re
import threading
import traceback

STATIC_DIR = config.STATIC_DIR

# Windows 控制台中文输出保护（配合 start.bat 的 chcp 65001）
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

# ★ 出厂数据：文案库 / 标签库（缺失才复制，不覆盖用户改过的）
try:
    config.ensure_dirs()
    from core import seeddata as _seeddata
    _seeddata.seed_into_data(log=lambda m: print(m, flush=True))
except Exception as _seed_e:
    print("  （出厂数据初始化跳过：%s）" % str(_seed_e)[:60], flush=True)

# ★ 2026-11-13：启动时校正"版本便签"。
#   · 便签不存在 → 写当前程序版本
#   · 便签比程序旧（开发时改了版本号没刷新）→ 刷成程序版本
#   · 便签比程序新（更新只换了文件、程序本体没换）→ 保留，让更新弹窗提示重更新
try:
    from core import updater as _upd0
    _code_v = str(getattr(config, "APP_VERSION", "") or "")
    _stamp_v = ""
    for _rel in ("_internal/version.txt", "version.txt"):
        _f0 = config.ROOT / _rel
        if _f0.is_file():
            _stamp_v = _f0.read_text(encoding="utf-8").strip()
            break
    if _code_v and (not _stamp_v or _upd0.is_newer(_code_v, _stamp_v)):
        _upd0.write_installed_version(_code_v)
except Exception:
    pass

_seed_boot = True

app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")
# ★ 2026-11-10：静态文件不缓存（否则改了前端浏览器还拿旧的，页面会空白/错乱）
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
app.config["TEMPLATES_AUTO_RELOAD"] = True


_ulog_boot_done = False


def _ulog_boot() -> None:
    """软件启动时写一行（只写一次）。"""
    global _ulog_boot_done
    if _ulog_boot_done:
        return
    _ulog_boot_done = True
    try:
        _ulog("软件已启动：v%s（release %s）PID=%s 目录=%s"
              % (getattr(config, "CHANNEL_VERSION", "") or
                 getattr(config, "APP_VERSION", ""),
                 getattr(config, "RELEASE_NO", 0), os.getpid(),
                 getattr(config, "ROOT", "")))
    except Exception:
        pass

@app.after_request
def _no_cache_html(resp):
    """★ 2026-11-01：HTML 一律不缓存，避免改了界面用户还看到旧页面"""
    try:
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype:
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            resp.headers["Pragma"] = "no-cache"
            resp.headers["Expires"] = "0"
    except Exception:
        pass
    return resp
app.config["MAX_CONTENT_LENGTH"] = config.MAX_UPLOAD_MB * 1024 * 1024
try:  # Flask 3 用 app.json.ensure_ascii，低版本用配置项
    app.json.ensure_ascii = False
except Exception:
    app.config["JSON_AS_ASCII"] = False

browsers = BrowserManager()

# ★ 千川任务队列要用同一个浏览器管理器（避免 profile 锁冲突）
try:
    from core import qctask as _qctask
    _qctask.set_browsers(browsers)
except Exception:
    pass

# ★ 启动「窗口守卫」和「全局快捷键 Ctrl+Alt+D」
#   用户要求：自动化期间 Chrome 窗口绝不出现、绝不抢前台；
#   只有 验证码 / 登录 / 用户点任务栏 / 用户按快捷键 这 4 种情况才允许显示。
try:
    from core import winwin as _winwin

    _winwin.remember_foreground()          # 记住启动前的前台窗口，用完还回去
    # ★★ 用户要求（十几次反馈后）：**不主动最小化任何窗口**。
    #   守卫线程会沉底/最小化不活跃的窗口，把它整个停掉，
    #   程序就再也不可能自己缩窗口了。
    #   想恢复：设环境变量 DOUYIN_WIN_GUARD=1
    import os as _os
    if _os.getenv("DOUYIN_WIN_GUARD", "") == "1":
        _guard = _winwin.GuardThread(interval=0.08)
        _guard.start()
    else:
        _guard = None
    _hotkey = _winwin.HotkeyThread()       # Ctrl+Alt+D
    _hotkey.start()
    import logging as _lg
    _lg.getLogger(__name__).info(
        "[窗口守卫] 已启动（80ms 轮询）；快捷键 Ctrl+Alt+D 注册=%s",
        getattr(_hotkey, "ok", False))
except Exception as _we:
    import logging as _lg2
    _lg2.getLogger(__name__).warning("[窗口守卫] 启动失败：%r", _we)

jobs = JobManager(RUNNER, browsers)
# ★ 2026-10-28：开启卡住检测看门狗（4 分钟没进展 → 自动刷新页面）
try:
    jobs.start_watchdog()
except Exception:
    pass

# ★ 启动时自动清理一次（只清孤儿图/临时文件/旧日志，不碰账号数据）
try:
    from core import cleanup as _cleanup
    _cleanup.run_quiet()
except Exception:
    pass
agent = Agent(jobs, browsers)

# 桌面版用它判断"界面窗口还开着吗"：
# 前端每隔 1 秒轮询一次，窗口一关就再也没有请求进来。
_LAST_SEEN = {"t": time.time()}


_SEEN_ONCE = {"v": False}


@app.before_request
def _touch_last_seen():
    _LAST_SEEN["t"] = time.time()
    _SEEN_ONCE["v"] = True


def last_seen() -> float:
    return _LAST_SEEN["t"]


# --------------------------------------------------------------------------
# 页面
# --------------------------------------------------------------------------
def _asset_version() -> str:
    """静态资源版本号：取 static 目录下最新修改时间。

    ★ 2026-11-12：以前 index.html 里写死 ?v=10700000，
      改了 pickcart.js 但版本号没变 → 浏览器一直用旧 JS
      （用户就反复遇到"账号又选不了"这类改了却没生效的问题）。
      现在每次启动自动按文件时间生成版本号，改了就一定拿新的。
    """
    import hashlib as _hl
    try:
        items = []
        for f in sorted(STATIC_DIR.rglob("*")):
            if f.is_file():
                items.append("%s|%d" % (f.name, int(f.stat().st_mtime)))
        return _hl.md5(";".join(items).encode("utf-8")).hexdigest()[:10]
    except Exception:
        return "1"


ASSET_VER = _asset_version()


@app.get("/")
def index():
    """返回 index.html，并把所有 ?v=xxx 换成当前资源版本（防缓存）。"""
    import re as _re
    try:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        html = _re.sub(r"\?v=[0-9A-Za-z]+", "?v=" + ASSET_VER, html)
        resp = app.response_class(html, mimetype="text/html")
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return resp
    except Exception:
        return send_from_directory(str(STATIC_DIR), "index.html")


@app.get("/logs/<path:name>")
def serve_log(name: str):
    return send_from_directory(str(config.LOG_DIR), name)


@app.get("/uploads/<path:name>")
def serve_upload(name: str):
    """给前端做图片/视频缩略预览用。"""
    return send_from_directory(str(config.UPLOAD_DIR), name)


@app.get("/avatars/<path:name>")
def serve_avatar(name: str):
    """账号头像（登录时抓下来落盘的本地图）。"""
    return send_from_directory(str(config.AVATAR_DIR), name)


@app.get("/favicon.ico")
def favicon():
    return ("", 204)


# --------------------------------------------------------------------------
# 统一状态（前端轮询这一个接口）
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# 选品（爬百应选品广场 → 界面展示）
# --------------------------------------------------------------------------
@app.get("/api/picks/douyin-history")
def api_picks_douyin_history():
    """选品用过的抖音号（头像 + 昵称 + 抖音号）。"""
    from core import picksdy

    items = []
    for it in picksdy.list_all():
        av = str(it.get("avatar") or "")
        items.append({
            "id": str(it.get("id") or ""),
            "nickname": str(it.get("nickname") or ""),
            "avatar_url": ("/picks-dy-avatar/" + av) if av else "",
            "uses": int(it.get("uses") or 0),
            "last_used": float(it.get("last_used") or 0),
        })
    return jsonify({"ok": True, "items": items})


@app.post("/api/picks/douyin-history/remove")
def api_picks_douyin_history_remove():
    from core import picksdy

    data = request.get_json(silent=True) or {}
    ok = picksdy.remove(str(data.get("id") or ""))
    return jsonify({"ok": bool(ok)})


@app.get("/picks-dy-avatar/<path:name>")
def picks_dy_avatar(name: str):
    from core import picksdy

    fp = picksdy.avatar_path(name)
    try:
        if fp.is_file():
            return send_file(str(fp), conditional=True)
    except Exception:
        pass
    return ("", 404)


@app.get("/api/pickcart")
def api_pickcart_state():
    """选品车：批次列表 + 当前批次 + 可选的大百应号。"""
    from core import pickcart

    sets = pickcart.list_sets(limit=20)
    sid = (request.args.get("set_id") or "").strip()
    cur = pickcart.get(sid) if sid else (pickcart.latest() or None)
    buyins = [{"id": a["id"], "name": a.get("display_name") or a["id"],
               "status": a.get("status"), "status_text": a.get("status_text")}
              for a in store.list_accounts(role="buyin")]
    # ★ 2026-11-09：豆包号带上今日额度（选品车分组里额度满的要禁用）
    def _db_row(a: dict) -> dict:
        row = {"id": a["id"], "name": a.get("display_name") or a["id"],
               "status": a.get("status")}
        try:
            from core import doubaoquota
            info = doubaoquota.info(a["id"])
            row["doubao_video_count"] = info["count"]
            row["doubao_video_limit"] = info["limit"]
            row["doubao_quota_full"] = info["full"]
        except Exception:
            pass
        return row

    doubaos = [_db_row(a) for a in store.list_accounts(role="doubao")]
    pubs = [{"id": a["id"], "name": a.get("display_name") or a["id"],
             "status": a.get("status")}
            for a in store.list_accounts(role="publish")]
    # ★ 抖音号：填了「抖音音频链接」时要用它去抖音取音频
    douyins = [{"id": a["id"], "name": a.get("display_name") or a["id"],
                "status": a.get("status")}
               for a in store.list_accounts(role="douyin")]
    return jsonify({"ok": True, "sets": sets, "set": cur,
                    "buyins": buyins, "doubaos": doubaos, "pubs": pubs,
                    "douyins": douyins})


@app.post("/api/pickcart/scrape")
def api_pickcart_scrape():
    data = request.get_json(silent=True) or {}
    try:
        res = jobs.start_pickcart_scrape({
            "buyin_account_id": (data.get("buyin_account_id") or "").strip(),
            "limit": data.get("limit") or 10,
        }, source="manual")
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "job": res})


@app.post("/api/pickcart/run")
def api_pickcart_run():
    data = request.get_json(silent=True) or {}
    try:
        res = jobs.start_pickcart_run({
            "set_id": (data.get("set_id") or "").strip(),
            "buyin_account_id": (data.get("buyin_account_id") or "").strip(),
            "groups": data.get("groups") or [],
            # ★ 排程/穿插这些开关以前没传进来（被丢掉了）
            "schedule_on": bool(data.get("schedule_on")),
            "alt_cart": bool(data.get("alt_cart")),
            "start_hour": data.get("start_hour") or 9,
            "end_hour": data.get("end_hour") or 18,
            "target_douyin": (data.get("target_douyin") or "").strip(),
            # ★ 串行模式：0=并行（默认） 1=按分组 2=按作品轮转
            "serial_mode": int(data.get("serial_mode") or 0),
            # ★ 人工审核：做完先存审核台
            "review_mode": bool(data.get("review_mode")),
            # ★ 发布间隔（分钟，0=不启用）
            "gap_minutes": float(data.get("gap_minutes") or 0),
        }, source="manual")
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    # 现在每组一个任务，把任务列表一起返回
    return jsonify({"ok": True, "jobs": res.get("jobs") or [],
                    "message": res.get("message") or "已开始"})


@app.post("/api/pickcart/item/delete")
def api_pickcart_item_delete():
    from core import pickcart

    data = request.get_json(silent=True) or {}
    ok = pickcart.remove_item(str(data.get("set_id") or ""),
                              int(data.get("index") if data.get("index") is not None else -1),
                              str(data.get("product_id") or ""))
    return jsonify({"ok": bool(ok)})


@app.post("/api/pickcart/delete")
def api_pickcart_delete():
    from core import pickcart

    data = request.get_json(silent=True) or {}
    ok = pickcart.delete(str(data.get("set_id") or ""))
    return jsonify({"ok": bool(ok)})


@app.post("/api/picks/delete")
def api_picks_delete():
    """
    删掉某一批已完成的选品（用户要求）。

    只删这一批的 json + 它的商品图，不碰别的批次、不碰账号和素材。
    """
    from core import picks as picks_store

    data = request.get_json(silent=True) or {}
    sid = (data.get("set") or data.get("id") or "").strip()
    try:
        res = picks_store.delete_set(sid)
    except Exception as exc:
        traceback.print_exc()
        return jsonify({"ok": False, "error": str(exc), "message": str(exc)}), 500

    # ⚠ list_sets() 返回的是**列表**（不是带 sets/current 的字典）
    try:
        sets = picks_store.list_sets() or []
    except Exception:
        sets = []

    if not res.get("ok"):
        return jsonify({"ok": False, "error": res.get("error"),
                        "message": res.get("error"), "sets": sets}), 400

    return jsonify({"ok": True, "message": res.get("message"),
                    "deleted": res.get("deleted", 0),
                    "images_removed": res.get("images_removed", 0),
                    "sets": sets})


def _official_link(url: str) -> str:
    """
    把百应的长链接转成**官方分享链接**。

    用户给的对照（关键）：
      要的：https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html
            ?id=3846311348745142466&origin_type=pc_buyin_selection_decision
      存的：...merch-promoting?commodity_id=3846700120594841674
            &product_id=3846311348745142466&...      ← product_id 在这里面

    commodity_id 和 product_id 是两个不同的 ID，官方分享链接用的是 product_id。
    所以哪怕数据库里存的是老的长链接，返回给前端时也能改成正确的。
    """
    import re as _re

    u = (url or "").strip()
    if not u:
        return ""
    if "haohuo.jinritemai.com" in u:
        return u
    pid = ""
    for pat in (r"product_id=(\d{8,})", r'"product_id"\s*:\s*"?(\d{8,})',
                r"[?&]id=(\d{8,})"):
        m = _re.search(pat, u)
        if m:
            pid = m.group(1)
            break
    if pid:
        return ("https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html"
                "?id=%s&origin_type=pc_buyin_selection_decision" % pid)
    return u


@app.get("/api/picks")
def api_picks():
    """取最新一批选品结果 + 定时设置 + 可选账号。"""
    from core import picks as picks_store
    from core import picksched

    sc = picks_store.schedule()
    sc["task"] = picksched.status()
    try:
        accs = store.list_accounts()
    except Exception:
        accs = []
    accounts = [{"id": a["id"], "name": a.get("display_name") or a.get("nickname") or "",
                 "is_buyin": config.ROLE_BUYIN in (a.get("roles") or []),
                # ★ 需求2：选品页「用哪个抖音号」下拉要用
                "is_douyin": config.ROLE_DOUYIN in (a.get("roles") or []),
                # ★ 需求2：千川号
                "is_qianchuan": config.ROLE_QC in (a.get("roles") or []),
                # ★ 购物车数量已达上限的账号要标出来
                "cart_limit": bool(a.get("cart_limit")),
                "roles": a.get("roles") or []}
                for a in accs]
    # 当前在跑的选品任务
    running = [j for j in jobs.running_jobs() if j.kind in ("picks", "oneclick")]
    return jsonify({
        "ok": True,
        "schedule": sc,
        "set": _picks_public(picks_store.latest((sc.get("prompt") or ""))),
        "sets": picks_store.list_sets(30),
        "accounts": accounts,
        "picks_running": bool(running),
        "picks_progress": (running[0].progress if running else 0),
        "picks_job": (running[0].to_dict(with_logs=False) if running else None),
    })


def _picks_public(doc):
    """把商品图从"文件名"变成界面能直接用的地址。"""
    if not doc:
        return None
    out = dict(doc)
    items = []
    for it in doc.get("items") or []:
        rec = dict(it)
        # 封面现在是从**素材库**来的（用户要求："截取图片放入素材库"），
        # 但老数据还存在 data/picks/img 下，所以两种都要能显示。
        img = (rec.get("image") or rec.get("image_url") or "").strip()
        src = (rec.get("image_source") or "").strip()
        if not img:
            rec["image"] = ""
        elif img.startswith("http") or img.startswith("/"):
            rec["image"] = img                      # 已经是完整地址
        elif src == "upload":
            rec["image"] = "/uploads/" + img        # 素材库
        else:
            # 不知道在哪 -> 先按素材库给，前端用 onerror 退回 /picks-img/
            rec["image"] = "/uploads/" + img
            rec["image_fallback"] = "/picks-img/" + img
        # 「一键发布」要用的链接和封面，统一给到前端
        _u = _official_link((rec.get("url") or "").strip())
        # 老数据里可能有店铺页/榜单页 —— 那不是商品，宁可空着也别给错的
        _low = (_u or "").lower()
        if any(b in _low for b in ("rank_id=", "shop-detail", "shop_id=", "/rank?",
                                   "trend_win", "trend_liv", "trend_live")):
            _u = ""
        rec["url"] = _u
        rec["url_pipeline"] = (rec.get("url_pipeline") or "").strip()
        # 按教程判断出来的结论和依据，原样交给前端
        rec["pick_tag"] = rec.get("pick_tag") or ""
        rec["pick_why"] = rec.get("pick_why") or ""
        rec["pick_key"] = rec.get("pick_key") or ""
        rec["pick_score"] = rec.get("pick_score") or 0
        rec["pick_data"] = {
            "销量": rec.get("pick_sales") or rec.get("pick_sold") or "",
            "已售": rec.get("pick_sold") or "",
            "带货人数": rec.get("pick_creators") or "",
            "浏览量": rec.get("pick_views") or "",
            "出单达人数": rec.get("pick_order_creators") or "",
            "下单转化率": rec.get("pick_conv") or "",
            "好评率": rec.get("pick_good") or "",
            "曲线": rec.get("pick_curve") or "",
            "有曲线图": bool(rec.get("pick_chart")),
        }
        items.append(rec)
    out["items"] = items
    return out


@app.get("/api/picks/sets")
def api_picks_sets():
    from core import picks as picks_store

    return jsonify({"ok": True, "sets": picks_store.list_sets(60)})


@app.get("/api/picks/set")
def api_picks_set():
    from core import picks as picks_store

    doc = picks_store.get(request.args.get("id", ""))
    if not doc:
        return jsonify({"ok": False, "error": "找不到这批结果", "message": "找不到这批结果"}), 404
    return jsonify({"ok": True, "set": _picks_public(doc)})


# --------------------------------------------------------------------------
# 一键成片：给商品链接 + 选三种账号 → 截图 → 生成 → 发布
# --------------------------------------------------------------------------
def _role_accounts(role: str):
    """按角色筛账号，附带登录状态，给界面下拉用。"""
    out = []
    try:
        accs = store.list_accounts()
    except Exception:
        accs = []
    for a in accs:
        if role not in (a.get("roles") or []):
            continue
        _item = {
            "id": a["id"],
            "name": a.get("display_name") or a.get("nickname") or "",
            "status": a.get("status") or "",
            "status_text": a.get("status_text") or "",
            # ★ 购物车数量已达上限的账号（下拉里标出来）
            "cart_limit": bool(a.get("cart_limit")),
        }
        # ★ 用户要求：豆包号今天额度满了，下拉里要提示「不能选」
        if role == config.ROLE_DOUBAO:
            try:
                import core.doubaoquota as _dq
                _item["doubao_quota_used"] = _dq.used(a["id"])
                _item["doubao_quota_limit"] = _dq.limit()
                _item["doubao_quota_full"] = _dq.is_full(a["id"])
            except Exception:
                _item["doubao_quota_full"] = False
        out.append(_item)
    return out


@app.get("/api/pipeline")
def api_pipeline_state():
    """一键成片页要的数据：三种角色的账号、上次填的、当前任务进度。"""
    from core import jsonstore

    pubs = _role_accounts(config.ROLE_PUBLISH)
    buys = _role_accounts(config.ROLE_BUYIN)
    doubs = _role_accounts(config.ROLE_DOUBAO)
    # ★ 抖音号：FFmpeg 优化要选一个号来「识别视频」（每组各自选）
    douys = _role_accounts(config.ROLE_DOUYIN)
    qcs = _role_accounts(config.ROLE_QC)

    last = {}
    last_file = config.DATA_DIR / "pipeline_last.json"
    try:
        if last_file.is_file():
            doc = jsonstore.read_json(last_file)
            if isinstance(doc, dict):
                last = doc
    except Exception:
        last = {}

    running = [j for j in jobs.running_jobs() if j.kind == "pipeline"]
    cur = running[0] if running else None
    # 没在跑就显示最近一次（让日志留在页面上）
    if cur is None:
        done = [j for j in jobs.list_jobs(30) if j.get("kind") == "pipeline"]
        cur = done[0] if done else None

    return jsonify({
        "ok": True,
        "accounts": {"publish": pubs, "buyin": buys, "doubao": doubs,
                     "douyin": douys},
        "defaults": {
            "publish": (pubs[0]["id"] if pubs else ""),
            "buyin": (buys[0]["id"] if buys else ""),
            "doubao": (doubs[0]["id"] if doubs else ""),
            "prompt": config.ONECLICK_DOUBAO_PROMPT,
            "cart": True,
        },
        "last": last,
        "running": bool(running),
        "running_count": len(running),
        "progress": (cur.get("progress") if running and cur else 0),
        "job": cur if isinstance(cur, dict) else (cur.to_dict() if cur else None),
        "jobs": [(x if isinstance(x, dict) else x.to_dict(with_logs=False))
                 for x in running],
    })


@app.post("/api/fangpin")
def api_fangpin():
    """
    仿品：每组 4 种账号（发布/百应/豆包/抖音）+ 目标抖音号 + 作品个数，
    程序去目标主页抓作品的购物车商品链接，再走一键发布的生成 + 发布。

    ⚠ 第 2 步只做**界面和校验**；真正的抓取/生成/发布在第 3、4 步。
    """
    payload = request.get_json(silent=True) or {}
    groups = payload.get("groups") or []
    if not isinstance(groups, list) or not groups:
        return jsonify({"ok": False, "error": "至少要有一组"}), 400
    if len(groups) > 10:
        return jsonify({"ok": False, "error": "一次最多 10 组"}), 400

    used = {"publish": set(), "buyin": set(), "doubao": set(), "douyin": set()}
    clean = []
    for gi, g in enumerate(groups, 1):
        if not isinstance(g, dict):
            return jsonify({"ok": False, "error": "第 %d 组格式不对" % gi}), 400
        pub = (g.get("publish_account_id") or "").strip()
        buy = (g.get("buyin_account_id") or "").strip()
        dou = (g.get("doubao_account_id") or "").strip()
        dy = (g.get("douyin_account_id") or "").strip()
        tgt = (g.get("target_douyin") or "").strip()
        if not (pub and buy and dou and dy):
            return jsonify({"ok": False,
                            "error": "第 %d 组要选齐发布号 / 百应号 / 豆包号 / 抖音号"
                                     % gi}), 400
        if not tgt:
            return jsonify({"ok": False, "error": "第 %d 组要填目标抖音号" % gi}), 400
        for role, aid in (("publish", pub), ("buyin", buy),
                          ("doubao", dou), ("douyin", dy)):
            if aid in used[role]:
                return jsonify({"ok": False,
                                "error": "第 %d 组的账号和前面的组重复了"
                                         "（同一个号不能同时出现在两个组里）"
                                         % gi}), 400
            used[role].add(aid)
        try:
            cnt = int(g.get("count") or 1)
        except Exception:
            cnt = 1
        # ★ 起始作品序号（用户要求）。**这里必须带上**——
        #   以前漏了这个字段，前端传了也会被这个白名单丢掉，
        #   所以「从第 2 个开始」实际还是从第 1 个开始。
        try:
            st = int(g.get("start") or 1)
        except Exception:
            st = 1
        st = max(1, min(200, st))
        clean.append({
            "start": st,
            "publish_account_id": pub, "buyin_account_id": buy,
            "doubao_account_id": dou, "douyin_account_id": dy,
            "target_douyin": tgt, "count": max(1, min(5, cnt)),
            "face_image": (g.get("face_image") or "").strip(),
            "bg_image": (g.get("bg_image") or "").strip(),
            "prompt": (g.get("prompt") or "").strip(),
            "tags": [str(t).strip() for t in (g.get("tags") or []) if str(t).strip()],
            "use_desc": bool(g.get("use_desc")),
            "cart": bool(g.get("cart")),
            # ★ 「通过 FFmpeg 优化」的音频链接
            "opt_link": (g.get("opt_link") or "").strip(),
            # ★ 需求2/4：勾了 FFmpeg 就要给这一组选抖音号；自主声明可关
            "douyin_web_account_id": (g.get("douyin_web_account_id")
                                       or g.get("douyin_account_id") or "").strip(),
            "declare_ai": (g.get("declare_ai") is not False),
            # ★ 新需求1：要不要截取这条作品的文案存进素材库
            "save_caption": bool(g.get("save_caption")),
            # ★ 新需求2：发布间隔（小时），0=立即发布
            "schedule_hours": float(g.get("schedule_hours") or 0),
            # ★ 豆包生成视频的秒数（4~15，0=用豆包默认）
            #   ⚠ 先看**本组**的，再看页面级的 —— 以前只读页面级，
            #     而前端是"每组各发一份"，所以永远拿到 0。
            "video_seconds": float(g.get("video_seconds")
                                   or payload.get("video_seconds") or 0),
            # ★ FFmpeg 目标时长（秒），0=按音频
            "opt_target_seconds": float(g.get("opt_target_seconds")
                                        or payload.get("opt_target_seconds") or 0),
            # ★ 商品短标题（页面级，空的就让 AI 生成）
            "cart_short_title": (g.get("cart_short_title")
                                 or payload.get("cart_short_title") or "").strip()[:10],
            # ★ 需求2：千川全域投放（勾了才做；每组各自选号）
            "qianchuan_enabled": bool(g.get("qianchuan_enabled")),
            "qianchuan_account_id": (g.get("qianchuan_account_id") or "").strip(),
            "qc_roi": float(g.get("qc_roi") or 0),
            "qc_budget": float(g.get("qc_budget") or 0),
        })

    # ★ 需求2：勾了千川全域投放就必须选一个千川号
    for _i2, _g2 in enumerate(clean, 1):
        if _g2.get("qianchuan_enabled") and not (
                _g2.get("qianchuan_account_id") or "").strip():
            return jsonify({"ok": False,
                            "error": "第 %d 组勾了千川全域投放，但没选千川号" % _i2,
                            "message": "第 %d 组勾了千川全域投放，但没选千川号" % _i2}), 400

    # ★ 把"前端到底传了什么"写进日志 —— 以后一眼能定位是前端没传还是后端丢了
    try:
        _vs = [g.get("video_seconds") for g in clean]
        _ot = [g.get("opt_target_seconds") for g in clean]
        _lf = config.LOG_DIR / "jobs.log"
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(_lf, "a", encoding="utf-8") as _fh:
            _fh.write("[%s][接口/仿品] 收到 video_seconds=%s "
                      "opt_target_seconds=%s（共 %d 组）\n"
                      % (time.strftime("%Y-%m-%d %H:%M:%S"), _vs, _ot,
                         len(clean)))
    except Exception:
        pass

    try:
        # ★ 人工审核：做完先存审核台
        res = jobs.start_fangpin({"groups": clean,
                                  "review_mode": bool(
                                      (request.get_json(silent=True) or {})
                                      .get("review_mode"))})
        return jsonify({"ok": True,
                        "jobs": res.get("jobs") or [],
                        "job": (res.get("jobs") or [{}])[0],
                        "message": res.get("message") or "仿品已开始"})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False,
                        "error": "%s: %s" % (type(exc).__name__, exc)}), 500


def _fp_targets_path():
    import config as _cfg
    return _cfg.DATA_DIR / "fangpin_targets.json"


def _fp_targets_load() -> dict:
    import json as _json
    try:
        f = _fp_targets_path()
        if f.is_file():
            d = _json.loads(f.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    return {}


def _fp_targets_save(doc: dict) -> None:
    import json as _json
    import os as _os
    try:
        f = _fp_targets_path()
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(_json.dumps(doc, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        _os.replace(str(tmp), str(f))
    except Exception:
        pass


@app.get("/api/fangpin/targets")
def api_fp_targets_list():
    """目标抖音号库：头像 + 昵称 + 抖音号。"""
    doc = _fp_targets_load()
    items = []
    for k, v in (doc or {}).items():
        if not isinstance(v, dict):
            continue
        items.append({
            "douyin_id": v.get("douyin_id") or k,
            "key": k,
            "nickname": v.get("nickname") or "",
            "avatar": v.get("avatar") or "",
            "home_url": v.get("home_url") or "",
            "saved_at": v.get("saved_at") or 0,
        })
    items.sort(key=lambda x: -(x.get("saved_at") or 0))
    return jsonify({"ok": True, "targets": items})


@app.post("/api/fangpin/targets")
def api_fp_targets_add():
    """
    添加一个目标抖音号（只填号也行，头像/昵称等跑一次仿品后自动补上）。
    """
    payload = request.get_json(silent=True) or {}
    dyid = (payload.get("douyin_id") or "").strip()
    if not dyid:
        return jsonify({"ok": False, "error": "请填目标抖音号"}), 400
    doc = _fp_targets_load()
    old = doc.get(dyid) or {}
    doc[dyid] = {
        "douyin_id": old.get("douyin_id") or dyid,
        "nickname": (payload.get("nickname") or old.get("nickname") or "").strip(),
        "avatar": (payload.get("avatar") or old.get("avatar") or "").strip(),
        "home_url": (payload.get("home_url") or old.get("home_url") or "").strip(),
        "saved_at": time.time(),
    }
    _fp_targets_save(doc)
    return jsonify({"ok": True, "target": doc[dyid],
                    "message": "已添加目标抖音号：%s" % dyid})


@app.delete("/api/fangpin/targets/<path:key>")
def api_fp_targets_del(key):
    doc = _fp_targets_load()
    if key in doc:
        doc.pop(key, None)
        _fp_targets_save(doc)
        return jsonify({"ok": True, "message": "已删除"})
    return jsonify({"ok": False, "error": "没有这个目标"}), 404


def _fp_block_file():
    import config as _cfg
    return _cfg.DATA_DIR / "fangpin_blocked.json"


@app.get("/api/fangpin/blocked")
def api_fp_blocked_list():
    """不可发布名单：带商品图片，方便一眼看出是哪个商品。"""
    import json as _json
    doc = {}
    try:
        f = _fp_block_file()
        if f.is_file():
            doc = _json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        doc = {}
    items = []
    for pid, v in (doc or {}).items():
        if not isinstance(v, dict):
            v = {"reason": str(v)}
        img = (v.get("image") or "").strip()
        url = ""
        if img:
            # image 可能是绝对路径（data/uploads/xxx.webp）也可能是文件名
            name = img.replace("\\", "/").split("/")[-1]
            if name:
                url = "/uploads/" + name
        items.append({
            "product_id": pid,
            "reason": v.get("reason") or "",
            "title": v.get("title") or "",
            "image": img,
            "image_url": url,
            "at": v.get("at") or 0,
        })
    items.sort(key=lambda x: -(x.get("at") or 0))
    return jsonify({"ok": True, "blocked": items, "count": len(items)})


@app.delete("/api/fangpin/blocked/<path:pid>")
def api_fp_blocked_del(pid):
    import json as _json
    import os as _os
    f = _fp_block_file()
    doc = {}
    try:
        if f.is_file():
            doc = _json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        doc = {}
    if pid in doc:
        doc.pop(pid, None)
        try:
            tmp = f.with_suffix(".json.tmp")
            tmp.write_text(_json.dumps(doc, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            _os.replace(str(tmp), str(f))
        except Exception:
            pass
        return jsonify({"ok": True, "message": "已从名单移除"})
    return jsonify({"ok": False, "error": "名单里没有这个商品"}), 404


@app.get("/api/fangpin/log")
def api_fangpin_log():
    """仿品的运行日志（第 2 步先返回一句说明）。"""
    try:
        latest = None
        for j in (jobs.list_jobs(limit=40) or []):
            if j.get("kind") == "fangpin":
                latest = j
                break
        if latest:
            lines = [x.get("msg", "") for x in (latest.get("logs") or [])]
            return jsonify({"ok": True, "text": "\n".join(lines),
                            "job": latest})
    except Exception:
        pass
    return jsonify({"ok": True, "text": "", "job": None})


@app.post("/api/batch")
def api_batch():
    """
    批量发布：每组一个关键词 + 作品个数（最多 3），
    程序自己搜商品、逐个跑「一键发布」的完整流程。
    """
    payload = request.get_json(silent=True) or {}
    try:
        res = jobs.start_keyword_batch(payload)
        # start_keyword_batch 现在返回 {ok, jobs:[...], message} —— 每组一个 job
        n = len(res.get("jobs") or [])
        return jsonify({"ok": True, "jobs": res.get("jobs") or [],
                        "job": (res.get("jobs") or [{}])[0],
                        "message": res.get("message")
                                   or ("批量发布已开始：%d 组并行运行" % n)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": "%s: %s"
                        % (type(exc).__name__, exc)}), 500


@app.post("/api/pipeline/picks-batch")
def api_pipeline_picks_batch():
    """选品页：勾选多个商品 → 一组账号顺序发完。"""
    data = request.get_json(silent=True) or {}
    try:
        res = jobs.start_picks_batch({
            "items": data.get("items") or [],
            "publish_account_id": (data.get("publish_account_id") or "").strip(),
            "buyin_account_id": (data.get("buyin_account_id") or "").strip(),
            "doubao_account_id": (data.get("doubao_account_id") or "").strip(),
            "douyin_web_account_id": (data.get("douyin_web_account_id") or "").strip(),
            "cart": bool(data.get("cart")),
            "prompt": (data.get("prompt") or "").strip(),
            "tags": data.get("tags") or [],
            "caption": (data.get("caption") or "").strip(),
            "cart_short_title": (data.get("cart_short_title") or "").strip(),
            "declare_ai": (data.get("declare_ai") is not False),
            "video_seconds": data.get("video_seconds") or 0,
            "opt_target_seconds": data.get("opt_target_seconds") or 0,
        }, source="manual")
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc), "message": str(exc)}), 400
    return jsonify({"ok": True, "job": res})


@app.get("/api/pipeline/picks-batch")
def api_pipeline_picks_batch_get():
    return jsonify({"ok": False, "error": "请用 POST"}), 405


@app.post("/api/pipeline")
def api_pipeline_start():
    """
    点「开始发布」：可以一次提交**多组**账号，同时跑（多窗口并发）。

    链接和"挂不挂购物车"是整个页面共用的；每组的提示词和标签可以不一样。
    """
    from core import jsonstore
    from core import picks as picks_store

    data = request.get_json(silent=True) or {}
    # ★ 人工审核：做完先存审核台
    data["review_mode"] = bool(data.get("review_mode"))
    url = (data.get("url") or "").strip()

    # 背景音乐：前端发的是 music_mode/music_keyword，后端内部用 music/music_hot，
    # 这里统一一下（两种写法都认）
    _pl_music = norm_music(data)
    # 每组也可能各有自己的音乐 —— 逐组归一化后塞回去
    _tasks = data.get("tasks")
    if isinstance(_tasks, list):
        _tasks = [dict(t, **norm_music(t)) if isinstance(t, dict) else t for t in _tasks]

    try:
        res = jobs.start_pipeline_batch({
            "url": url,
            "cart": bool(data.get("cart")),
            "tasks": _tasks,
            # 兼容老的单任务写法
            "publish_account_id": (data.get("publish_account_id") or "").strip(),
            **_pl_music,
            "buyin_account_id": (data.get("buyin_account_id") or "").strip(),
            "doubao_account_id": (data.get("doubao_account_id") or "").strip(),
            "prompt": (data.get("prompt") or "").strip(),
            "tags": data.get("tags") or [],
        }, source="manual")
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc), "message": str(exc)}), 400

    ids = [j.get("id") for j in (res.get("jobs") or []) if j.get("id")]
    if not ids:
        errs = [j.get("error") for j in (res.get("jobs") or []) if j.get("error")]
        msg = errs[0] if errs else "任务没提交成功"
        return jsonify({"ok": False, "error": msg, "message": msg}), 400

    # 记下来，下次进页面回填
    try:
        # ★ 只存"看起来像真数据"的，避免把调试用的 p / x.com 存进去，
        #   下次进页面又填回来（用户反馈过提示词里莫名出现一个 p）。
        def _clean_task(t):
            if not isinstance(t, dict):
                return None
            u = str(t.get("url") or "").strip()
            pr = str(t.get("prompt") or "").strip()
            if not u.startswith("http"):
                return None
            if "x.com" in u:          # 调试用的假链接
                return None
            if len(pr) < 4:            # 太短的提示词不要回填
                t = dict(t)
                t["prompt"] = ""
            return t

        _tasks = [x for x in (data.get("tasks") or []) if _clean_task(x)]
        _tasks = [_clean_task(x) for x in _tasks]
        _real_url = "" if "x.com" in (url or "") else url
        if _real_url or _tasks:
            jsonstore.write_json(config.DATA_DIR / "pipeline_last.json", {
                "url": _real_url, "cart": bool(data.get("cart")),
                "tasks": _tasks or [],
            })
    except Exception:
        pass

    n = len(ids)
    return jsonify({
        "ok": True, "job_ids": ids, "count": n,
        "message": ("已开始 %d 个任务，会同时跑（每组的日志在下面分开显示）" % n)
                   if n > 1 else "已开始：百应截图 → 豆包生成 → 发布作品",
    })


@app.get("/api/pipeline/tags")
def api_pipeline_tags():
    """
    给「视频标签」用的素材库标签 + 一个类目提示词。

    用户可以「随机选 5 个」，也可以自己加。
    """
    from core import media
    from core import picks as picks_store

    from core import tagpool

    info = tagpool.info()
    tags = info.get("tags") or []
    groups = []
    try:
        m = media.all_tags() or {}
        groups = [str(g[0]) if isinstance(g, (list, tuple)) else str(g)
                  for g in (m.get("groups") or [])][:50]
    except Exception:
        pass

    # 类目提示：优先用最近那次选品的品类词，其次用上次填的提示词
    hint = ""
    try:
        sc = picks_store.schedule()
        hint = (sc.get("prompt") or "").strip()
        if not hint:
            doc = picks_store.latest() or {}
            hint = (doc.get("prompt") or "").strip()
    except Exception:
        pass

    return jsonify({"ok": True, "tags": tags, "groups": groups, "hint": hint,
                    "pool": info.get("pool") or [],
                    "media_tags": info.get("media_tags") or [],
                    "file": "data/tag_pool.json",
                    "suggest": ["好物推荐", "种草", "日常分享", "必买", "推荐"]})


@app.post("/api/pipeline/tags")
def api_pipeline_tags_save():
    """管理标签库：加 / 删 / 重置（「随机选 5 个」就是从这儿取素材）。"""
    from core import tagpool

    data = request.get_json(silent=True) or {}
    action = (data.get("action") or "add").strip()
    if action == "bulk":
        # 批量录入：一大段文字里的标签全提出来加进去
        res = tagpool.add_bulk(data.get("text") or data.get("tags") or "")
        skip = res.get("skipped") or []
        msg = "批量录入完成：新增 %d 个（共 %d 个）" % (res.get("added", 0),
                                                      res.get("total", 0))
        if skip:
            msg += "；有 %d 条太长被跳过（超过 20 字的不当标签）" % len(skip)
        info = tagpool.info()
        return jsonify({"ok": True, "message": msg, "tags": info["tags"],
                        "pool": info["pool"], "added": res.get("added", 0),
                        "skipped": skip})
    if action == "add":
        tagpool.add(data.get("tags") or data.get("tag") or "")
        msg = "已加进标签库"
    elif action == "remove":
        tagpool.remove(data.get("tag") or "")
        msg = "已从标签库删掉"
    elif action == "set":
        tagpool.set_tags(data.get("tags") or [])
        msg = "标签库已更新"
    elif action == "reset":
        tagpool.reset()
        msg = "已恢复默认标签"
    else:
        return jsonify({"ok": False, "error": "不认识的操作：%s" % action,
                        "message": "不认识的操作：%s" % action}), 400
    info = tagpool.info()
    return jsonify({"ok": True, "message": msg, "tags": info["tags"],
                    "pool": info["pool"]})


@app.post("/api/picks/run")
def api_picks_run():
    """手动抓一次。"""
    from core import picks as picks_store

    data = request.get_json(silent=True) or {}
    prompt = (data.get("prompt") or "").strip()
    # ★ 需求2：按抖音号选品时不需要品类词，改校验目标抖音号
    _kind = (data.get("source_kind") or "keyword").strip()
    if _kind == "douyin":
        if not (data.get("target_douyin") or "").strip():
            return jsonify({"ok": False, "error": "请填目标抖音号",
                            "message": "请填目标抖音号"}), 400
        if not (data.get("douyin_account_id") or "").strip():
            return jsonify({"ok": False, "error": "请选一个用来操作的抖音号",
                            "message": "请选一个用来操作的抖音号"}), 400
        prompt = prompt or ("抖音号_" + (data.get("target_douyin") or "").strip())
    if not prompt:
        return jsonify({"ok": False, "error": "请先填要选的品类", "message": "请先填要选的品类"}), 400
    # 把这次用的品类记下来，界面上下次直接带出来
    try:
        if _kind != "douyin":      # 抖音号模式不覆盖上次的品类
            picks_store.set_schedule(prompt=prompt,
                                     account_id=(data.get("account_id") or "").strip(),
                                     top=int(data.get("top") or 20))
    except Exception:
        pass
    try:
        res = jobs.start_picks({"prompt": prompt,
                                "account_id": (data.get("account_id") or "").strip(),
                                "top": int(data.get("top") or 20),
                                # ★ 需求2：来源二选一
                                #   keyword（默认，老逻辑） / douyin（按目标抖音号抓）
                                "source_kind": (data.get("source_kind") or "keyword").strip(),
                                "target_douyin": (data.get("target_douyin") or "").strip(),
                                "douyin_account_id": (data.get("douyin_account_id") or "").strip(),
                                # ⚠ 这里不能用 `or "sales"` —— 用户"都不勾"时前端发的是
                                #   空串，`"" or "sales"` 会变成 "sales"，随机抓取就永远生效不了。
                                #   也不能直接写成 (data.get("sort_by") or "")：那样
                                #   没传这个字段的老调用方会从"按销量"变成"随机"。
                                #   所以按"字段在不在"来区分。
                                "sort_by": (data.get("sort_by", "sales") or "").strip()},
                               source="manual")
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc), "message": str(exc)}), 400
    return jsonify({"ok": True, "job_id": res.get("id"),
                    "message": "已开始抓取「%s」，看下面的任务日志" % prompt})


@app.post("/api/picks/schedule")
def api_picks_schedule():
    """保存定时设置，并同步到 Windows 计划任务。"""
    from core import picks as picks_store
    from core import picksched

    data = request.get_json(silent=True) or {}
    sc = picks_store.set_schedule(
        enabled=bool(data.get("enabled")),
        time=(data.get("time") or "08:30"),
        prompt=(data.get("prompt") or "").strip(),
        account_id=(data.get("account_id") or "").strip(),
        top=int(data.get("top") or 20),
    )
    if not sc.get("enabled"):
        picksched.remove()
        return jsonify({"ok": True, "schedule": sc, "message": "已关闭定时抓取"})
    r = picksched.sync_to_settings()
    return jsonify({"ok": bool(r.get("ok")), "schedule": sc,
                    "message": r.get("message") or "已保存"})


@app.post("/api/picks/oneclick")
def api_picks_oneclick():
    """
    点商品卡片的「一键运行」：复制链接 → 百应截图 → 豆包生成 → 创作者中心发布。
    """
    data = request.get_json(silent=True) or {}
    pick_id = (data.get("pick_id") or "").strip()
    if not pick_id:
        return jsonify({"ok": False, "error": "没带商品 id", "message": "没带商品 id"}), 400

    # 没指定发布号就用设置里的默认（勾了"发布号"角色的第一个）
    pub = [x for x in (data.get("publish_account_ids") or []) if x]
    if not pub:
        try:
            for a in store.list_accounts():
                if config.ROLE_PUBLISH in (a.get("roles") or []):
                    pub = [a["id"]]
                    break
        except Exception:
            pub = []

    try:
        res = jobs.start_oneclick({
            "pick_id": pick_id,
            "doubao_prompt": (data.get("doubao_prompt") or "").strip(),
            "only_shot": bool(data.get("only_shot")),
            "buyin_account_id": (data.get("buyin_account_id") or "").strip(),
            "publish_account_ids": pub,
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc), "message": str(exc)}), 400
    return jsonify({"ok": True, "job_id": res.get("id"),
                    "message": "已开始：截图 → 豆包生成 → 发布（看任务日志）"})


@app.get("/picks-img/<path:name>")
def picks_img(name: str):
    """商品图。存在 data/picks/img 下，按文件名取。"""
    from core import picks as picks_store

    safe = os.path.basename(name)
    path = picks_store.IMG_DIR / safe
    if not path.is_file():
        return ("", 404)
    return send_file(str(path))


# ==========================================================================
# 背景音乐
# ==========================================================================
def _accounts_with_quota():
    """
    账号列表 + 豆包今日生成次数。

    用户要求：控制台账号那里要能看到豆包号生成了几次。
    只在**豆包号**上挂这几个字段，别的角色不挂（免得界面显示 0/0）。
    """
    try:
        accs = store.list_accounts()
    except Exception:
        return []
    out = []
    for a in accs:
        try:
            rec = doubaoquota.decorate(dict(a))
        except Exception:
            rec = dict(a)
        # ★ 角色标记统一在这里补（账号页 / 仿品页 / 千川页都要用）
        roles = rec.get("roles") or []
        rec["is_publish"] = config.ROLE_PUBLISH in roles
        rec["is_buyin"] = config.ROLE_BUYIN in roles
        rec["is_doubao"] = config.ROLE_DOUBAO in roles
        rec["is_douyin"] = config.ROLE_DOUYIN in roles
        rec["is_qianchuan"] = getattr(config, "ROLE_QC", "qianchuan") in roles
        out.append(rec)
    return out


def _music_dir():
    d = config.DATA_DIR / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


@app.route("/api/music/upload", methods=["POST"])
def api_music_upload():
    """
    上传一个音乐文件，返回本地路径（发布时把路径填进 music_file）。

    收 mp3/wav/m4a/aac/flac/ogg，最大 config.MUSIC_UPLOAD_MAX_MB。
    """
    try:
        f = request.files.get("file") or request.files.get("music")
        if f is None:
            return jsonify({"ok": False, "error": "没收到文件",
                            "message": "没收到文件"}), 400
        raw_name = (f.filename or "").strip()
        ext = Path(raw_name).suffix.lower()
        if ext not in config.MUSIC_EXTS:
            msg = "只支持 %s 这几种格式" % "、".join(config.MUSIC_EXTS)
            return jsonify({"ok": False, "error": msg, "message": msg}), 400

        import secrets

        stamp = time.strftime("%Y%m%d_%H%M%S")
        safe = "bgm_%s_%s%s" % (stamp, secrets.token_hex(3), ext)
        dst = _music_dir() / safe
        f.save(str(dst))

        size = dst.stat().st_size
        max_bytes = int(config.MUSIC_UPLOAD_MAX_MB) * 1024 * 1024
        if size > max_bytes:
            try:
                dst.unlink()
            except Exception:
                pass
            msg = ("文件太大（%.1f MB），最多 %d MB"
                   % (size / 1048576, config.MUSIC_UPLOAD_MAX_MB))
            return jsonify({"ok": False, "error": msg, "message": msg}), 400

        size_text = ("%.1f MB" % (size / 1048576)) if size >= 1048576 \
            else ("%.0f KB" % (size / 1024))

        duration_text = ""
        try:
            import wave

            if ext == ".wav":
                with wave.open(str(dst), "rb") as w:
                    secs = w.getnframes() / float(w.getframerate() or 1)
                    duration_text = "%d:%02d" % (int(secs) // 60, int(secs) % 60)
        except Exception:
            pass

        rel = str(dst.relative_to(config.ROOT)).replace("\\", "/")
        return jsonify({
            "ok": True, "path": rel, "name": raw_name or safe, "saved_as": safe,
            "size": size, "size_text": size_text, "duration_text": duration_text,
            "message": "音乐已上传：%s（%s）" % (raw_name or safe, size_text),
        })
    except Exception as exc:
        traceback.print_exc()
        return jsonify({"ok": False, "error": str(exc), "message": str(exc)}), 500


@app.route("/api/music/uploaded", methods=["GET"])
def api_music_uploaded():
    """列一下已经上传过的音乐，方便复用。"""
    try:
        out = []
        for f in sorted(_music_dir().glob("*"), key=lambda x: -x.stat().st_mtime):
            if f.suffix.lower() not in config.MUSIC_EXTS or not f.is_file():
                continue
            sz = f.stat().st_size
            out.append({
                "path": str(f.relative_to(config.ROOT)).replace("\\", "/"),
                "name": f.name,
                "size_text": ("%.1f MB" % (sz / 1048576)) if sz >= 1048576
                             else ("%.0f KB" % (sz / 1024)),
            })
            if len(out) >= 30:
                break
        return jsonify({"ok": True, "files": out, "count": len(out)})
    except Exception as exc:
        return jsonify({"ok": True, "files": [], "count": 0, "error": str(exc)})


@app.route("/api/music/hot", methods=["GET"])
def api_music_hot():
    """
    看一眼发布页当前的热门音乐。

    ⚠ 严格来说这要开浏览器+登录态才能拿，所以这里不强求：
    有缓存就返回缓存，没有就返回空数组（前端只当提示，不报错）。
    真正选音乐是在发布时做的。
    """
    try:
        cache = config.DATA_DIR / "hot_music.json"
        if cache.is_file():
            doc = json.loads(cache.read_text(encoding="utf-8"))
            musics = doc.get("musics") or []
            if musics:
                return jsonify({"ok": True, "musics": musics[:20],
                                "cached_at": doc.get("at", ""),
                                "hint": "点发布时会自动选第一首"})
    except Exception:
        pass
    return jsonify({
        "ok": True, "musics": [],
        "hint": "发布时会自动用发布页「推荐音乐」里的第一首，这里不用选",
    })


@app.post("/api/force-stop")
def api_force_stop():
    """
    **强制停止**：取消所有任务 + 关闭所有浏览器窗口 + 杀掉残留浏览器进程，
    但**软件本身继续运行**（不像 /api/shutdown 那样退出）。

    用在：任务卡住了、浏览器窗口关不干净、想一键回到干净状态。
    """
    from core.browser import kill_leftover_browsers

    detail = {"jobs": 0, "contexts": 0, "killed": 0, "errors": []}

    # ① 停掉所有任务 —— force=True 会把"跑了但卡死/根本没跑起来"的也一起判死
    try:
        d = jobs.force_stop_all()
        detail["jobs"] = d.get("jobs", 0)
        detail["killed_pre"] = d.get("killed", 0)
        detail["errors"].extend(d.get("errors") or [])
    except Exception as exc:
        detail["errors"].append("停任务：%s" % exc)

    # ② 关掉所有浏览器 context
    try:
        detail["contexts"] = len(browsers.open_accounts())
        RUNNER.run(browsers.close_all(), timeout=20.0)
    except Exception as exc:
        detail["errors"].append("关浏览器：%s" % exc)

    # ③ 杀残留进程（父进程还在，但浏览器可能已经成孤儿了）
    try:
        detail["killed"] = kill_leftover_browsers()
    except Exception as exc:
        detail["errors"].append("清残留：%s" % exc)

    # ④ ★ 兜底补杀：卡住的协程可能在几秒后才被唤醒，
    #   那时它可能又拉起一个浏览器 -> 用户看到"点了强制停止还在开窗口"。
    #
    #   ⚠ 但**绝不能杀掉之后新开的任务**（用户反馈：停止后马上开新活，
    #     新活的窗口被这个补杀一起干掉）。
    #   所以补杀每轮都先看"有没有比这次停止更晚开始的运行中任务"，
    #   有就立刻收手。
    try:
        import threading as _th

        _stop_at = time.time()

        def _reap():
            import time as _t
            for delay in (2.0, 4.0, 6.0):
                _t.sleep(delay)
                try:
                    for _j in jobs.running_jobs():
                        _created = float(getattr(_j, "created_at", 0) or 0)
                        if _created >= _stop_at:
                            print("[强制停止] 检测到新任务，停止补杀")
                            return
                        if getattr(_j, "status", "") in ("running",):
                            # 还有老任务在跑（正在退出），继续补杀没问题
                            pass
                    kill_leftover_browsers()
                except Exception:
                    pass

        _th.Thread(target=_reap, name="force-stop-reaper", daemon=True).start()
    except Exception:
        pass

    msg = "已强制停止：任务 %d 个、浏览器窗口 %d 个" % (detail["jobs"], detail["contexts"])
    if detail["killed"]:
        msg += "、清理残留进程 %d 个" % detail["killed"]
    msg += "。软件继续运行，可以接着用。"
    return jsonify({"ok": True, "message": msg, "detail": detail})


@app.post("/api/shutdown")
def api_shutdown():
    """
    彻底关闭：停掉所有任务 → 关闭所有浏览器 → 杀掉残留进程，然后退出程序。

    界面上「停止运行」右边的「退出」按钮调这个。
    """
    import threading

    def _later():
        time.sleep(0.6)                       # 先把响应发回去
        _shutdown("用户点了退出")
        os._exit(0)                           # 硬退出，确保不留后台

    threading.Thread(target=_later, daemon=True).start()
    return jsonify({"ok": True, "message": "正在停止所有任务并关闭浏览器…"})


@app.get("/api/state")
def api_state():
    return jsonify(
        {
            "ok": True,
            "accounts": _accounts_with_quota(),
            # ★ 2026-11-04：/api/state 每秒都被界面轮询，别再带上所有任务日志
            #   （原来一次 400+ KB，任务一多就把接口拖慢/拖超时）
            "jobs": jobs.list_state_jobs(),
            "open_accounts": browsers.open_accounts(),
            "agent": {"running": agent.running, "status": agent.status_text},
            "picks_running": any(j.kind in ("picks", "oneclick")
                                 for j in jobs.running_jobs()),
            "pipeline_running": any(j.kind == "pipeline" for j in jobs.running_jobs()),
            "pipeline_progress": next((j.progress for j in jobs.running_jobs()
                                       if j.kind == "pipeline"), 0),
            "picks_progress": next((j.progress for j in jobs.running_jobs()
                                    if j.kind in ("picks", "oneclick")), 0),
            "settings": store.public_settings(),
            "video": {
                "providers": VideoService.provider_list(),
                "ffmpeg": bool(find_ffmpeg()),
                "durations": list(config.VIDEO_DURATIONS),
                "resolutions": ["480p", "720p", "1080p"],
                "ratios": ["16:9", "9:16", "1:1"],
            },
            "server_time": time.time(),
            "config": {
                "headless": config.HEADLESS,
                "login_timeout": config.LOGIN_TIMEOUT,
                "keep_browser_open": config.KEEP_BROWSER_OPEN,
                "upload_dir": str(config.UPLOAD_DIR),
                "profile_dir": str(config.PROFILE_DIR),
                "post_types": list(config.POST_TYPES),
                "publish_modes": list(config.PUBLISH_MODES),
                "image_max": config.IMAGE_MAX,
                "text_max_chars": config.TEXT_MAX_CHARS,
            },
        }
    )


# --------------------------------------------------------------------------
# 设置（DeepSeek API Key 等）
# --------------------------------------------------------------------------
@app.post("/api/tts/preview")
def api_tts_preview():
    """某个音色的试听样本（缓存到 uploads，重复点不再花钱）。"""
    from core import tts as _tts
    data = request.get_json(silent=True) or {}
    voice = str(data.get("voice") or "").strip() or "Cherry"
    text = str(data.get("text") or "").strip() or "你好，我是这个声音，这是一段试听。"
    cache = config.UPLOAD_DIR / ("tts_preview_%s.m4a" % "".join(
        c for c in voice if c.isalnum() or c in "-_"))
    if cache.is_file() and cache.stat().st_size > 3000:
        return jsonify({"ok": True, "cached": True, "voice": voice,
                        "url": "/uploads/%s" % cache.name, "file": str(cache)})
    st = store.load_settings() or {}
    try:
        path = RUNNER.run(_tts.synthesize(
            text,
            api_key=str(st.get("tts_api_key") or ""),
            voice=voice,
            language=str(st.get("tts_language") or ""),
            rate=float(st.get("tts_rate") or 1.0),
            target_seconds=0,
        ), timeout=150)
        try:
            import shutil as _sh
            _sh.copyfile(path, cache)
            out = cache
        except Exception:
            out = path
        return jsonify({"ok": True, "voice": voice, "file": str(out),
                        "url": "/uploads/%s" % Path(out).name})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)[:200]}), 400


def _tts_mat_dir():
    d = config.DATA_DIR / "tts_instruct"
    d.mkdir(parents=True, exist_ok=True)
    return d


@app.get("/api/tts/materials")
def api_tts_materials():
    """语音指令素材库：列出保存好的指令文档。"""
    out = []
    for f in sorted(_tts_mat_dir().glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            txt = f.read_text(encoding="utf-8", errors="replace").strip()
        except Exception:
            continue
        out.append({"name": f.stem, "text": txt, "chars": len(txt)})
    return jsonify({"ok": True, "items": out})


@app.post("/api/tts/materials")
def api_tts_materials_save():
    """保存一条指令（可直接传 text，或上传 .txt/.md 文档）。"""
    d = _tts_mat_dir()
    name = ""
    text = ""
    f = request.files.get("file")
    if f and f.filename:
        raw = f.read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("gbk", "replace")
        name = (Path(f.filename).stem or "").strip()
    else:
        data = request.get_json(silent=True) or {}
        text = str(data.get("text") or "").strip()
        name = str(data.get("name") or "").strip()
    text = text.strip()
    if not text:
        return jsonify({"ok": False, "error": "内容为空"}), 400
    if not name:
        name = "指令_" + time.strftime("%m%d_%H%M%S")
    _bad_chars = set('\\/:*?"<>|')
    safe = "".join(c for c in name if c not in _bad_chars).strip()[:40] or "指令"
    (d / (safe + ".txt")).write_text(text, encoding="utf-8")
    return jsonify({"ok": True, "name": safe, "text": text})


@app.post("/api/tts/materials/delete")
def api_tts_materials_delete():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    f = _tts_mat_dir() / (name + ".txt")
    try:
        if f.is_file():
            f.unlink()
        return jsonify({"ok": True})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)[:120]}), 400


@app.post("/api/tts/test")
def api_tts_test():
    """设置页「试听/测试」：用当前音色合成一小段，返回文件路径。"""
    from core import tts as _tts
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "").strip() or "这是一段测试语音。"
    st = store.load_settings() or {}
    try:
        _prov = str(data.get("provider") or st.get("tts_provider") or "qwen").lower()
        _voice = str(data.get("voice") or "").strip() or str(st.get("tts_voice") or "")
        if _prov == "volc" and not data.get("voice"):
            _voice = str(st.get("volc_speaker") or "")
        path = RUNNER.run(_tts.synthesize(
            text,
            api_key=str(st.get("tts_api_key") or ""),
            voice=_voice,
            language=str(st.get("tts_language") or ""),
            rate=float(st.get("tts_rate") or 1.0),
            target_seconds=float(st.get("tts_seconds") or 0),
        ), timeout=120)
        return jsonify({"ok": True, "file": str(path),
                        "url": "/uploads/%s" % path.name})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)[:200]}), 400


@app.get("/api/settings")
def api_settings_get():
    return jsonify({"ok": True, "settings": store.public_settings()})


@app.post("/api/settings")
def api_settings_set():
    payload = request.get_json(silent=True) or {}
    patch = {}
    for key in (
        "deepseek_api_key", "deepseek_base_url", "deepseek_model",
        "default_publish_mode", "agent_extra_prompt",
        "video_provider", "video_duration", "video_resolution", "video_ratio",
        "agnes_api_key", "agnes_base_url", "agnes_model",
        "ark_api_key", "ark_base_url", "ark_model",
        "dashscope_api_key", "dashscope_base_url",
        "dashscope_model_i2v", "dashscope_model_t2v",
        "buyin_account_id", "doubao_account_id", "cart_enabled_by_default",
        "vision_model", "copy_title_max",
        # ★ 口播语音（qwen3-tts-flash）
        "tts_enabled", "tts_api_key", "tts_voice", "tts_language",
        "tts_rate", "tts_seconds",
        # ★ 2026-11-17：口播混音电平
        "tts_gain_db", "tts_bg_gain",
        "tts_provider", "volc_api_key", "volc_speaker", "tts_instruct",
        # 千川 API（巨量引擎开放平台）
        "oceanengine_app_id", "oceanengine_secret",
        "oceanengine_advertiser_id", "oceanengine_auth_code",
        "oceanengine_refresh_token",
    ):
        if key in payload:
            patch[key] = payload[key]
    # 密钥字段传空字符串 = "不修改"，避免前端回显空值把 Key 清掉
    for field in store.SECRET_FIELDS:
        if field in patch and not str(patch[field]).strip():
            patch.pop(field)
    if patch.get("default_publish_mode") and patch["default_publish_mode"] not in config.PUBLISH_MODES:
        patch.pop("default_publish_mode", None)
    if "video_provider" in patch and patch["video_provider"] not in list(config.VIDEO_PROVIDERS) + [""]:
        patch.pop("video_provider", None)
    if "video_duration" in patch:
        try:
            patch["video_duration"] = int(patch["video_duration"])
        except Exception:
            patch.pop("video_duration", None)
    store.save_settings(patch)
    return jsonify({"ok": True, "settings": store.public_settings(), "message": "已保存设置"})


# --------------------------------------------------------------------------
# AI 视频生成
# --------------------------------------------------------------------------
@app.get("/api/video/providers")
def api_video_providers():
    return jsonify({
        "ok": True,
        "providers": VideoService.provider_list(),
        "ffmpeg": bool(find_ffmpeg()),
        "durations": list(config.VIDEO_DURATIONS),
    })


@app.post("/api/video/generate")
def api_video_generate():
    payload = request.get_json(silent=True) or {}
    prompt = (payload.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"ok": False, "error": "请先写一句提示词，描述你想要的画面"}), 400

    try:
        duration = int(payload.get("duration") or config.VIDEO_DEFAULT_DURATION)
    except Exception:
        duration = config.VIDEO_DEFAULT_DURATION
    if duration not in config.VIDEO_DURATIONS:
        return jsonify({"ok": False, "error": "时长只能是 %s 秒" % " / ".join(map(str, config.VIDEO_DURATIONS))}), 400

    images = payload.get("images") or []
    if isinstance(images, str):
        images = [images]
    resolved = []
    for item in images:
        if not item:
            continue
        if str(item).startswith(("http://", "https://", "data:")):
            resolved.append(str(item))
            continue
        try:
            resolved.append(_resolve_upload(str(item)))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    video_in = ""
    if payload.get("video"):
        try:
            video_in = _resolve_upload(str(payload["video"]))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    req = {
        "prompt": prompt,
        "duration": duration,
        "images": resolved,
        "video": video_in,
        "resolution": (payload.get("resolution") or "").strip(),
        "ratio": (payload.get("ratio") or "").strip(),
        "provider": (payload.get("provider") or "").strip(),
    }
    job = flask_jobs_start_generate(req, source=(payload.get("source") or "manual"))
    if isinstance(job, dict) and job.get("error"):
        return jsonify({"ok": False, "error": job["error"]}), 400
    return jsonify({"ok": True, "job": job})


def flask_jobs_start_generate(req, source="manual"):
    """启动生成任务，顺便把"能不能跑"的问题提前拦下来。"""
    from core.video_gen import PROVIDER_CLASSES, plan_segments

    settings = store.load_settings()
    provider_name = (req.get("provider") or settings.get("video_provider") or "").strip()
    if not provider_name:
        return {"error": "还没选择视频生成供应商，请到「设置 → AI 视频生成」里选一个并填 API Key"}
    if provider_name not in PROVIDER_CLASSES:
        return {"error": "不认识的供应商：%s" % provider_name}
    provider = PROVIDER_CLASSES[provider_name](settings)
    if not provider.api_key():
        return {"error": "供应商「%s」还没配置 API Key" % provider.label}
    segments = plan_segments(int(req.get("duration") or 5), provider.max_duration)
    if len(segments) > 1 and not find_ffmpeg():
        return {
            "error": "生成 %d 秒需要把 %d 段视频拼接起来，但还没装 ffmpeg。"
                     "请到「设置 → AI 视频生成」点「一键下载 ffmpeg」，或改成 5 秒 / 10 秒。"
                     % (req["duration"], len(segments))
        }
    return jobs.start_generate(req, source=source)


@app.get("/api/tools/ffmpeg")
def api_ffmpeg_status():
    path = find_ffmpeg()
    return jsonify({"ok": True, "installed": bool(path), "path": path})


@app.post("/api/tools/ffmpeg/install")
def api_ffmpeg_install():
    if find_ffmpeg():
        return jsonify({"ok": True, "already": True, "message": "ffmpeg 已经装好了"})
    return jsonify({"ok": True, "job": jobs.start_ffmpeg_install()})


# --------------------------------------------------------------------------
# 百应选品：提取商品图和商品链接
# --------------------------------------------------------------------------
@app.post("/api/doubao/generate")
def api_doubao_generate():
    """用豆包网页版生成视频（走浏览器，不用 API Key）。"""
    payload = request.get_json(silent=True) or {}
    prompt = (payload.get("prompt") or "").strip()
    probe = bool(payload.get("probe"))
    if not prompt and not probe:
        return jsonify({"ok": False, "error": "请填写提示词"}), 400
    images = payload.get("images") or []
    if isinstance(images, str):
        images = [images]
    req = {
        "prompt": prompt,
        "probe": probe,
        "images": [str(i) for i in images if str(i).strip()],
        "account_id": (payload.get("account_id") or "").strip(),
    }
    try:
        job = jobs.start_doubao_video(req, source=(payload.get("source") or "manual"))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    return jsonify({"ok": True, "job": job})


@app.get("/api/doubao/accounts")
def api_doubao_accounts():
    """可以拿来登录豆包的账号 —— 只列「豆包号」。"""
    accounts = [
        {"id": a["id"], "nickname": a["display_name"], "status": a["status_text"]}
        for a in store.list_accounts(role=config.ROLE_DOUBAO)
    ]
    return jsonify({
        "ok": True,
        "accounts": accounts,
        "all_count": len(store.list_accounts()),
    })


@app.get("/api/links")
def api_links_list():
    """商品链接库（选品时抓到的链接都在这，可以复制）。"""
    from core import links as links_mod

    kw = (request.args.get("keyword") or "").strip()
    return jsonify({"ok": True, "links": links_mod.list_links(keyword=kw)})


@app.delete("/api/links/<link_id>")
def api_links_delete(link_id: str):
    from core import links as links_mod

    n = links_mod.remove_link(link_id=link_id)
    if not n:
        return jsonify({"ok": False, "error": "链接不存在"}), 404
    return jsonify({"ok": True, "removed": n})


@app.post("/api/links/clear")
def api_links_clear():
    from core import links as links_mod

    return jsonify({"ok": True, "removed": links_mod.clear_links()})


# --------------------------------------------------------------------------
# 自动更新
# --------------------------------------------------------------------------
@app.get("/api/accounts/need-login")
def api_accounts_need_login():
    """哪些账号登录态过期了、需要重新登录（界面顶部横幅用）。"""
    need = store.list_need_login()
    return jsonify({
        "count": len(need),
        "accounts": [{
            "id": a.get("id"),
            "display_name": a.get("display_name"),
            "roles": a.get("roles"),
            "role_short": a.get("role_short"),
            "reason": a.get("login_expired_reason") or "",
            "expired_at": a.get("login_expired_at") or 0,
        } for a in need],
    })


@app.post("/api/cover/candidates")
def api_cover_candidates():
    """
    从视频里抽 5~9 帧做封面候选，并给出推荐（清晰度+亮度+层次打分）。

    参数：{name: "素材文件名", count: 7}
    返回：{ok, frames:[{index, at, file, score, ...}], best_index}
    """
    from core import cover, media

    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "要指定素材文件名"}), 400
    item = media.find_media(name) if hasattr(media, "find_media") else None
    path = None
    if isinstance(item, dict):
        path = item.get("path")
    if not path:
        for d in (config.UPLOAD_DIR, config.GEN_DIR):
            cand = Path(d) / name
            if cand.is_file():
                path = str(cand)
                break
    if not path or not Path(path).is_file():
        return jsonify({"ok": False, "error": "找不到素材：%s" % name}), 404

    try:
        count = int(payload.get("count") or config.COVER_DEFAULT_FRAMES)
        res = cover.candidates(Path(path), count=count)
        # 抽帧目录名带上，界面用它取图
        res["token"] = Path(res["frames"][0]["path"]).parent.name
        return jsonify(res)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/api/cover/upload")
def api_cover_upload():
    """
    用户自己传一张封面图（也可以直接用素材库里已有的图）。

    返回 {ok, token, file} —— 和抽帧接口返回一样的形状，
    所以发布时那条 cover_token + cover 的传递链不用改。
    """
    from werkzeug.utils import secure_filename

    config.ensure_dirs()
    token = "cover_upload"
    d = Path(config.TMP_DIR) / token
    d.mkdir(parents=True, exist_ok=True)

    src_name = ""
    fh = request.files.get("file")
    if fh is not None and fh.filename:
        # 走上传
        ext = Path(fh.filename).suffix.lower()
        if ext not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
            return jsonify({"ok": False, "error": "封面只支持 jpg / png / webp / bmp"}), 400
        name = "upload_%s%s" % (time.strftime("%H%M%S"), ext)
        fh.save(str(d / name))
        src_name = name
    else:
        # 走"用素材库里已有的图"
        payload = request.get_json(silent=True) or {}
        media_name = (payload.get("name") or "").strip()
        if not media_name:
            return jsonify({"ok": False, "error": "没传文件，也没指定素材"}), 400
        cand = None
        for base in (config.UPLOAD_DIR, config.GEN_DIR):
            p2 = Path(base) / media_name
            if p2.is_file():
                cand = p2
                break
        if cand is None:
            return jsonify({"ok": False, "error": "素材库里没找到：%s" % media_name}), 404
        import shutil as _sh

        name = "media_%s" % media_name
        _sh.copy2(str(cand), str(d / name))
        src_name = name

    target = d / src_name
    if not target.is_file() or target.stat().st_size < 1024:
        return jsonify({"ok": False, "error": "封面图太小或没保存成功"}), 400
    return jsonify({"ok": True, "token": token, "file": src_name,
                    "size": target.stat().st_size})


@app.get("/api/cover/frame/<token>/<name>")
def api_cover_frame(token, name):
    """取封面候选帧图片。"""
    from flask import send_from_directory

    if ".." in token or ".." in name or "/" in token or "\\" in token:
        return jsonify({"ok": False, "error": "非法路径"}), 400
    d = Path(config.TMP_DIR) / token
    if not d.is_dir():
        return jsonify({"ok": False, "error": "候选帧已过期，请重新抽帧"}), 404
    return send_from_directory(str(d), name)


@app.get("/api/stats")
def api_stats_report():
    """数据报表：每个账号最新一次抓到的播放/点赞/粉丝 + 变化。"""
    from core import stats

    return jsonify(stats.report())


@app.post("/api/stats/collect")
def api_stats_collect():
    """去创作者中心抓一次数据（账号 id 可选，不给就抓所有发布号）。"""
    from core import stats

    payload = request.get_json(silent=True) or {}
    ids = payload.get("account_ids") or []
    res = jobs.start_stats(ids)
    return jsonify(res)


@app.get("/api/reports")
def api_reports_list():
    from core import report

    return jsonify({"items": report.list_reports(), "dir": str(config.DATA_DIR / "reports")})


@app.get("/api/reports/download/<path:name>")
def api_reports_download(name):
    from flask import send_from_directory

    return send_from_directory(str(config.DATA_DIR / "reports"), name, as_attachment=True)


@app.post("/api/publish/ai_copy")
def api_publish_ai_copy():
    """
    由 AI 生成「标题 + 描述 + 话题标签」。

    会尽量把上下文凑全：素材标签/备注、购物车商品标题、模板库风格、用户补充要求。
    没配 DeepSeek Key 也不会失败 —— 退回用模板库拼一套。
    """
    from core import copywriter

    payload = request.get_json(silent=True) or {}
    files = payload.get("files") or []
    cart = (payload.get("cart") or "").strip()
    hint = (payload.get("hint") or "").strip()
    try:
        res = copywriter.generate(
            files=files, cart=cart, hint=hint,
            use_ai=bool(payload.get("use_ai", True)),
            analyze_video=bool(payload.get("analyze_video", True)),
        )
        return jsonify(res)
    except Exception as exc:
        return jsonify({"ok": False, "error": "生成文案失败：%s" % exc}), 500


@app.get("/api/templates")
def api_templates_list():
    from core import templates as tpl

    return jsonify({
        "items": tpl.list_templates(kind=request.args.get("kind") or "",
                                    category=request.args.get("category") or ""),
        "categories": tpl.categories(),
        "kinds": [{"value": k, "label": tpl.KIND_LABELS.get(k, k)} for k in tpl.KINDS],
    })


@app.post("/api/templates")
def api_templates_add():
    from core import templates as tpl

    payload = request.get_json(silent=True) or {}
    try:
        item = tpl.add_template(payload.get("text") or "",
                                kind=payload.get("kind") or "title",
                                category=payload.get("category") or "通用")
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "item": item, "categories": tpl.categories()})


@app.delete("/api/templates")
def api_templates_remove():
    from core import templates as tpl

    payload = request.get_json(silent=True) or {}
    ok = tpl.remove_template(tpl_id=payload.get("id") or "",
                             text=payload.get("text") or "",
                             index=int(payload.get("index") or 0))
    return jsonify({"ok": ok, "categories": tpl.categories()})


@app.get("/api/media/search")
def api_media_search():
    """素材搜索/筛选：关键词 + 标签 + 分组 + 类型 + 排序。"""
    from core import media

    kw = request.args.get("q") or ""
    tags = [t for t in (request.args.get("tags") or "").split(",") if t.strip()]
    group = request.args.get("group") or ""
    kind = request.args.get("kind") or ""
    src = request.args.get("source") or media.SOURCE_ALL
    sort = request.args.get("sort") or "new"
    items = media.search_media(keyword=kw, tags=tags, group=group, kind=kind,
                               source=src, sort=sort)
    return jsonify({"ok": True, "items": items, "count": len(items),
                    "facets": media.all_tags()})


@app.post("/api/media/tags")
def api_media_tags():
    """给素材打标签 / 设分组 / 写备注。"""
    from core import media

    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "缺少 name"}), 400
    meta = media.set_tags(name, tags=payload.get("tags"),
                          group=payload.get("group"), note=payload.get("note"))
    return jsonify({"ok": True, "meta": meta, "facets": media.all_tags()})


@app.post("/api/media/batch")
def api_media_batch():
    """批量：删除 / 加标签 / 去标签 / 设分组。"""
    from core import media

    payload = request.get_json(silent=True) or {}
    names = payload.get("names") or []
    action = (payload.get("action") or "delete").strip()
    if not names:
        return jsonify({"ok": False, "error": "没有选中任何素材"}), 400
    res = media.batch(names, action=action, tags=payload.get("tags") or [],
                      group=payload.get("group") or "")
    res["facets"] = media.all_tags()
    return jsonify(res)


@app.post("/api/diag/export")
def api_diag_export():
    """
    一键诊断包：日志 + 页面截图 + DOM 快照 + 脱敏配置 + 版本信息 → zip。

    截图必须在浏览器线程里做，所以这里用 runner 调度。
    """
    from core import diag

    payload = request.get_json(silent=True) or {}
    note = (payload.get("note") or "").strip()
    try:
        info = diag.export(reason=note)
        tmp = info["tmp"]
        items = list(info["items"])

        # 浏览器截图 + DOM（拿不到也不影响打包）
        try:
            from core.runner import RUNNER

            notes = RUNNER.run(diag._capture_browsers(tmp))
        except Exception as exc:
            notes = ["截图失败（不影响其它内容）：%s" % exc]
        diag.add_browser_capture(tmp, notes or [])
        items.append("browser_pages.txt")
        for f in sorted((tmp / "screenshots").glob("*.png")) if (tmp / "screenshots").is_dir() else []:
            items.append("screenshots/%s" % f.name)
        if (tmp / "dom").is_dir():
            for f in sorted((tmp / "dom").glob("*.txt")):
                items.append("dom/%s" % f.name)

        out = diag.make_zip(tmp, items)
        return jsonify({
            "ok": True,
            "name": out.name,
            "path": str(out),
            "size": out.stat().st_size,
            "items": items,
            "message": "诊断包已生成（配置里的 API Key 已脱敏）",
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": "生成诊断包失败：%s" % exc,
                        "trace": traceback.format_exc()[-1500:]}), 500


@app.get("/api/diag/list")
def api_diag_list():
    d = config.DATA_DIR / "diag"
    out = []
    if d.is_dir():
        for f in sorted(d.glob("*.zip"), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
            out.append({"name": f.name, "size": f.stat().st_size,
                        "at": f.stat().st_mtime})
    return jsonify({"items": out, "dir": str(d)})


@app.get("/api/diag/download/<path:name>")
def api_diag_download(name):
    from flask import send_from_directory

    d = config.DATA_DIR / "diag"
    return send_from_directory(str(d), name, as_attachment=True)


@app.get("/api/faq")
def api_faq_list():
    """常用问题列表（界面点一下就能填进输入框）。"""
    from core import faq

    return jsonify({"items": faq.list_faq()})


@app.post("/api/faq")
def api_faq_add():
    from core import faq

    payload = request.get_json(silent=True) or {}
    try:
        item = faq.add_faq(payload.get("text") or "")
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "item": item, "items": faq.list_faq()})


@app.delete("/api/faq")
def api_faq_remove():
    from core import faq

    payload = request.get_json(silent=True) or {}
    ok = faq.remove_faq(faq_id=payload.get("id") or "",
                        text=payload.get("text") or "",
                        index=int(payload.get("index") or 0))
    return jsonify({"ok": ok, "items": faq.list_faq()})


@app.get("/api/update/rollbacks")
def api_update_rollbacks():
    """有哪些可以回滚的版本。"""
    from core import updater

    return jsonify({"items": updater.list_rollbacks(), "current": updater.current_version()})


@app.post("/api/update/rollback")
def api_update_rollback():
    """回滚到上一版（只换程序文件，data 目录不动）。"""
    from core import updater

    payload = request.get_json(silent=True) or {}
    try:
        res = updater.rollback(name=(payload.get("name") or "").strip())
        return jsonify({
            "ok": True,
            "version": res.get("version"),
            "message": "正在回滚到 v%s，程序马上会自动关闭并替换，之后自动重开。"
                       "你的账号、登录态、API Key、素材、链接库都会保留。" % res.get("version"),
        })
    except updater.UpdateError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": "回滚失败：%s" % exc}), 500


@app.get("/api/update/channels")
def api_update_channels():
    """可用更新通道。**非维护者只会拿到稳定版**，所以朋友那版看不到测试版。"""
    from core import updater

    return jsonify({
        "maintainer": bool(getattr(config, "IS_MAINTAINER", False)),
        "channels": [{"value": v, "label": l} for v, l in updater.available_channels()],
        "current": getattr(config, "UPDATE_CHANNEL", "stable"),
    })


@app.get("/api/diag/imports")
def api_diag_imports():
    """打包后自检：确认动态用到的模块真的被打进了 exe。"""
    out = {}
    for name in ("core.template", "core.tts", "core.postproc", "core.videoopt",
                 "core.updater", "core.doubaoquota"):
        try:
            __import__(name)
            out[name] = "ok"
        except Exception as exc:
            out[name] = "FAIL: %s" % str(exc)[:80]
    return jsonify({"ok": all(v == "ok" for v in out.values()), "modules": out})


@app.post("/api/doubao/probe")
def api_doubao_probe():
    """诊断豆包页面：打开一次豆包，检查关键元素是否找得到，并存现场。

    用户反馈"豆包那边老出问题但看不出原因"，这个接口就是给他一个
    一键自检按钮：返回输入框/发送/上传/推荐条是否命中 + 截图路径。
    """
    from core import store as _st
    from core import doubao_web as _dw

    data = request.get_json(silent=True) or {}
    aid = str(data.get("account_id") or "").strip()
    accs = _st.list_accounts(role="doubao")
    if not aid:
        aid = str(accs[0]["id"]) if accs else ""
    if not aid:
        return jsonify({"ok": False, "error": "账号库里没有豆包号"}), 400

    async def _go():
        import asyncio as _a
        ctx, page = await jobs.browsers.open_context(aid)
        try:
            try:
                await page.goto("https://www.doubao.com/chat/", timeout=60000)
            except Exception:
                pass
            await _a.sleep(2.0)
            client = _dw.DoubaoWebClient(page, ctx, lambda m: None,
                                         account_id=aid, browsers=jobs.browsers)
            try:
                await client._close_download_popup()
            except Exception:
                pass
            try:
                await client._disable_suggestions()
            except Exception:
                pass
            res = await page.evaluate(
                """() => {
                  const vis = (el) => {
                    if (!el) return false;
                    const b = el.getBoundingClientRect();
                    if (b.width < 5 || b.height < 5) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  const q = (s) => { try { return document.querySelector(s); } catch (e) { return null; } };
                  const sels = ['button[class*="send"]', '[class*="send-btn"]',
                                '[aria-label*="发送"]'];
                  let send = '';
                  for (const s of sels) { if (vis(q(s))) { send = s; break; } }
                  return {
                    url: location.href,
                    input: !!vis(q('div[contenteditable="true"]')) || !!vis(q('textarea')),
                    send: send,
                    upload: !!q('input[type="file"]'),
                    videoEls: document.querySelectorAll('video').length,
                    title: (document.title || '').slice(0, 80)
                  };
                }""")
            shot = await client.dump_debug("probe")
            return {"elements": res, "debug_dir": shot}
        finally:
            try:
                await jobs.browsers.close_context(aid)
            except Exception:
                pass

    try:
        out = RUNNER.run(_go(), timeout=180)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)[:200]}), 500
    return jsonify({"ok": True, **out})


@app.get("/api/accounts/health")
def api_accounts_health():
    """账号健康总览：各角色可用数、额度满数、需登录数。"""
    from core import doubaoquota as _dq

    out = {}
    for role in ("doubao", "publish", "douyin", "buyin", "qianchuan"):
        try:
            accs = store.list_accounts(role=role)
        except Exception:
            accs = []
        full = 0
        need_login = 0
        if role == "doubao":
            for a in accs:
                try:
                    if _dq.info(a["id"]).get("full"):
                        full += 1
                except Exception:
                    pass
        for a in accs:
            try:
                if a.get("need_login") or a.get("status") == "need_login":
                    need_login += 1
            except Exception:
                pass
        out[role] = {"total": len(accs), "quota_full": full,
                     "need_login": need_login,
                     "usable": max(0, len(accs) - need_login)}
    return jsonify({"ok": True, "roles": out,
                    "quota_limit": _dq.limit()})


@app.get("/api/update/check")
def api_update_check():
    """检查有没有新版本（不安装）。"""
    from core import updater

    channel = (request.args.get("channel") or "").strip()
    info = updater.check(channel=channel)
    info["channel_name"] = updater.channel_name(info.get("channel", ""))
    return jsonify(info)


@app.get("/api/update/log")
def api_update_log():
    """把更新日志的最后若干行返回给界面（超时时直接显示，不用找文件）。"""
    out = {}
    try:
        import config as _cfg
        for name, rel in (("apply", _cfg.DATA_DIR / "logs" / "update_apply.log"),
                          ("error", _cfg.DATA_DIR / "update_error.log")):
            try:
                if rel.is_file():
                    with open(rel, "r", encoding="utf-8", errors="replace") as fh:
                        lines = fh.readlines()
                    out[name] = [x.rstrip() for x in lines[-40:]]
                    out[name + "_path"] = str(rel)
                else:
                    out[name] = []
                    out[name + "_path"] = str(rel) + "（还没有）"
            except Exception as exc:
                out[name] = ["读日志失败：%r" % (exc,)]
    except Exception as exc:
        out["apply"] = ["拿不到日志：%r" % (exc,)]
    return jsonify({"ok": True, "log": out})


@app.get("/api/update/progress")
def api_update_progress():
    """更新进度（界面每 0.5 秒拉一次画进度条）。"""
    from core import updater

    return jsonify({"ok": True, "progress": updater.progress_state()})


@app.get("/api/update/verify")
def api_update_verify():
    """启动时调用：核对上一次更新到底成没成。"""
    from core import updater

    return jsonify({"ok": True, "result": updater.verify_after_startup()})


@app.post("/api/update/install")
def api_update_install():
    """
    第 1 步：**后台下载 + 解压**新版本（不阻塞，界面靠 /api/update/progress 画进度条）。

    下载是最慢的一步，放在软件还开着的时候做完；
    等用户点「立即更新」时只剩一个很快的文件替换，软件马上就能退。
    """
    from core import updater

    payload = request.get_json(silent=True) or {}
    channel = (payload.get("channel") or "").strip()
    try:
        res = updater.install_async(channel=channel)
        return jsonify(res)
    except updater.UpdateError as exc:
        return jsonify({"ok": False, "error": str(exc), "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": "下载失败：%s" % exc,
                        "message": "下载失败：%s" % exc}), 500


def _ulog(msg: str) -> None:
    """更新流程的日志 —— 出问题时用户把 data/logs/update_apply.log 发来就行。"""
    try:
        import config as _cfg

        d = _cfg.DATA_DIR / "logs"
        d.mkdir(parents=True, exist_ok=True)
        import time as _t

        line = "[%s][主程序] %s\n" % (
            _t.strftime("%Y-%m-%d %H:%M:%S"), msg)
        # ★ 日志轮转：超 1MB 只留最近 800 行。
        #   以前只追加不轮转，旧内容（甚至好几天前的）会一直堆着，
        #   界面上"最后 25 行"就可能全是**旧的失败记录**，把人误导。
        try:
            _lf = d / "update_apply.log"
            _max = 1024 * 1024
            if _lf.is_file() and _lf.stat().st_size > _max:
                _lines = _lf.read_text(encoding="utf-8",
                                       errors="replace").splitlines()
                _lf.write_text("\n".join(_lines[-800:]) + "\n", encoding="utf-8")
        except Exception:
            pass
        # ① 详细日志（每一步）
        with open(d / "update_apply.log", "a", encoding="utf-8") as fh:
            fh.write(line)
        # ② ★ 再镜像一份到 data/update_error.log ——
        #   界面上一直提示用户发这个文件，但以前根本没写它，
        #   导致「数据目录里找不到错误文件」。现在两个都有。
        with open(_cfg.DATA_DIR / "update_error.log", "a",
                  encoding="utf-8") as fh2:
            fh2.write(line)
    except Exception:
        pass


@app.post("/api/update/apply")
@app.get("/api/update/go")


def api_update_apply():
    """★ 2026-11-09 重写：照抄"桌面 2"的标准做法。

    这里**只做三件事**：
      ① 写一行日志（保证日志永远不是空的）
      ② 把「更新器进程」分离启动（它自己弹进度窗、自己下载、自己替换、自己重启）
      ③ 立刻返回 ok，然后主程序 1.2 秒后自己退出
    不预检、不找包、不下载、不等待 —— 那些都在更新器进程里做，
    所以前端不会再有"等 90 秒"的情况。
    """
    from core import updater

    st = updater.progress_state() or {}
    payload = request.get_json(silent=True) or {}
    zip_path = str(payload.get("zip") or st.get("zip") or "").strip()
    remote_url = str(payload.get("url") or st.get("url") or "").strip()
    _info = updater.last_check() or {}
    if not remote_url:
        # ★ 只有「检查更新」明确说有新版本时，才用缓存里的地址
        if not _info.get("has_update"):
            _ulog("没有新版本（缓存 has_update=%r），拒绝启动更新器"
                  % _info.get("has_update"))
            return jsonify({
                "ok": False,
                "error": "当前已经是最新版本（v%s），不需要更新"
                         % (getattr(config, "CHANNEL_VERSION", "")
                            or getattr(config, "APP_VERSION", "")),
            }), 400
        remote_url = str(_info.get("download_url") or _info.get("url") or "").strip()

    _ulog("=" * 56)
    _ulog("收到更新请求 v%s PID=%s post=%s"
          % (getattr(config, "CHANNEL_VERSION", "") or
             getattr(config, "APP_VERSION", ""), os.getpid(),
             request.method))
    _ulog("地址=%r 本地包=%r" % (remote_url, zip_path))

    if not remote_url and not zip_path:
        _ulog("没有更新地址 -> 让用户先点「检查更新」")
        return jsonify({"ok": False,
                        "error": "还没有下载地址：先点一次「检查更新」再点更新"}), 400

    # 守卫：地址里的版本号如果比本机旧，拒绝（防降级死循环）
    try:
        import re as _re2
        _m = _re2.search(r"DouyinPublisher-(\d+(?:\.\d+)*)\.zip", remote_url or "")
        if _m:
            _want = _m.group(1)
            _cur = str(getattr(config, "CHANNEL_VERSION", "")
                       or getattr(config, "APP_VERSION", ""))

            def _pv(t):
                nums = []
                for part in str(t or "").strip().lstrip("vV").split("."):
                    d = "".join(ch for ch in part if ch.isdigit())
                    nums.append(int(d) if d else 0)
                while len(nums) < 3:
                    nums.append(0)
                return tuple(nums[:4])

            if _pv(_want) <= _pv(_cur):
                _ulog("守卫拦下：地址 %s <= 本机 %s" % (_want, _cur))
                return jsonify({"ok": False,
                                "error": "下载地址指向旧版本 %s（本机 %s）" % (_want, _cur)}), 400
        else:
            # URL 里没有版本号（比如 DouyinPublisher-win64.zip）→ 用检查结果里的版本比
            _remote_ver = str(_info.get("remote") or "").strip()
            _cur = str(getattr(config, "CHANNEL_VERSION", "")
                       or getattr(config, "APP_VERSION", ""))
            if _remote_ver and _pv(_remote_ver) <= _pv(_cur):
                _ulog("守卫拦下：远端版本 %s <= 本机 %s" % (_remote_ver, _cur))
                return jsonify({"ok": False,
                                "error": "服务器上就是 %s，和本机一样（%s），不用更新"
                                         % (_remote_ver, _cur)}), 400
    except Exception:
        pass

    # ★ 2026-11-16：改用「批处理更新器」（不再拿主程序自己当更新器）
    #   老做法会让 DouyinPublisher.exe / python3.dll / libcrypto-3.dll 被自己锁住，
    #   复制报 WinError 32，永远更新不成功（朋友那台就是整排 WinError 32）。
    st_now = updater.progress_state() or {}
    staged = str(st_now.get("staged") or "").strip()
    try:
        _staged_ok = bool(staged) and Path(staged).is_dir()
    except Exception:
        _staged_ok = False
    if not _staged_ok:
        _ulog("还没下载好更新包（staged=%r）→ 让前端先下载" % staged)
        return jsonify({
            "ok": False, "need_install": True,
            "error": "更新包还没下载完：先下载（带进度条），下完再替换文件"
        }), 409

    want = str(st_now.get("version") or "").strip()
    if not want:
        # 直接读解压好的版本号（最可靠，不依赖点检查更新时缓存的结果）
        try:
            _vf = Path(staged) / "_internal" / "version.txt"
            if _vf.is_file():
                want = _vf.read_text(encoding="utf-8").strip()
        except Exception:
            pass
    if not want:
        want = str(_info.get("remote") or "").strip()
    try:
        updater.write_expect(want)
    except Exception:
        pass

    log_path = str(config.DATA_DIR / "logs" / "update_bat.log")
    try:
        app_dir = (Path(sys.executable).resolve().parent
                   if getattr(sys, "frozen", False) else config.ROOT)
        bat = updater.write_update_bat(staged, app_dir, os.getpid(), want,
                                       log_path, updater.update_result_path())
        updater.clear_update_result()
        res = updater.launch_update_bat(bat, log_path)
        _ulog("launch_update_bat -> %r" % (res,))
    except Exception as exc:
        _ulog("批处理更新器生成失败：%s" % exc)
        res = {"ok": False, "error": "生成更新脚本失败：%s" % str(exc)[:120]}

    if not res.get("ok"):
        # 兜底：退回老的"自身当更新器"（虽然会失败，但至少留下日志）
        try:
            res = updater.launch_updater(remote_url, wait_pid=os.getpid(),
                                         log_path=log_path)
            _ulog("fallback launch_updater -> %r" % (res,))
        except Exception:
            pass
    if not res.get("ok"):
        return jsonify({"ok": False,
                        "error": res.get("error") or "更新器没能启动"}), 500

    # 更新器起来了 → 主程序自己退出（文件被占用，更新器在等它退）
    def _bye():
        time.sleep(1.2)
        try:
            _ulog("主程序退出，交给更新器（pid=%s）" % res.get("pid"))
        except Exception:
            pass
        os._exit(0)

    threading.Thread(target=_bye, daemon=True, name="update-bye").start()
    return jsonify({"ok": True, "started": True,
                    "updater_pid": res.get("pid"), "log": res.get("log"),
                    "message": "更新器已启动，软件马上关闭"})


@app.get("/api/update/startup")
def api_update_startup():
    """启动时的静默检查：只返回有没有新版，不打扰用户。"""
    from core import updater

    if not getattr(config, "UPDATE_CHECK_ON_START", True):
        return jsonify({"ok": True, "enabled": False})
    try:
        info = updater.check()
        info["enabled"] = True
        info["channel_name"] = updater.channel_name(info.get("channel", ""))
        return jsonify(info)
    except Exception as exc:
        return jsonify({"ok": False, "enabled": True, "error": str(exc)})


@app.get("/api/product/accounts")
def api_product_accounts():
    """可以拿来登录百应的账号 —— 只列「百应号」。"""
    accounts = [
        {"id": a["id"], "nickname": a["display_name"], "status": a["status_text"]}
        for a in store.list_accounts(role=config.ROLE_BUYIN)
    ]
    return jsonify({
        "ok": True,
        "accounts": accounts,
        "picked": store.public_settings().get("buyin_account_id", ""),
        "all_count": len(store.list_accounts()),
    })


@app.post("/api/product/extract")
def api_product_extract():
    payload = request.get_json(silent=True) or {}
    keyword = (payload.get("keyword") or "").strip()
    url = (payload.get("url") or "").strip()
    probe = bool(payload.get("probe"))
    if not probe and not keyword and not url:
        return jsonify({"ok": False, "error": "请填写商品链接，或者填一个搜索关键词"}), 400
    if url and not url.startswith("http"):
        return jsonify({"ok": False, "error": "商品链接必须以 http 开头"}), 400

    req = {
        "keyword": keyword,
        "url": url,
        "probe": probe,
        "download": bool(payload.get("download", True)),
        "image_limit": int(payload.get("image_limit") or 5),
        "top": int(payload.get("top") or 0),
        "limit": int(payload.get("limit") or 12),
        "account_id": (payload.get("account_id") or "").strip(),
    }
    if not req["probe"] and not keyword and not url:
        return jsonify({"ok": False, "error": "请填写商品链接，或者填一个搜索关键词"}), 400
    try:        job = jobs.start_product(req, source=(payload.get("source") or "manual"))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    return jsonify({"ok": True, "job": job})


# --------------------------------------------------------------------------
# 智能体
# --------------------------------------------------------------------------
@app.post("/api/agent/send")
def api_agent_send():
    payload = request.get_json(silent=True) or {}
    text = (payload.get("text") or "").strip()
    attachments = payload.get("attachments") or []
    if not text and not attachments:
        return jsonify({"ok": False, "error": "说点什么，或者先上传素材"}), 400
    try:
        agent.send(text, attachments)
    except AgentError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 409
    return jsonify({"ok": True})


@app.get("/api/agent/state")
def api_agent_state():
    try:
        since = int(request.args.get("since", 0))
    except Exception:
        since = 0
    return jsonify({"ok": True, **agent.state(since)})


@app.post("/api/agent/confirm")
def api_agent_confirm():
    """用户点了「确认执行」/「取消」。"""
    data = request.get_json(silent=True) or {}
    token = str(data.get("token") or "").strip()
    ok = bool(data.get("ok", True))
    if not token:
        return jsonify({"ok": False, "error": "缺 token"}), 400
    try:
        res = agent.confirm_pending(token, ok=ok)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)[:160]}), 400
    return jsonify(res)


@app.get("/api/agent/pending")
def api_agent_pending():
    try:
        pend = getattr(agent, "_pending", {}) or {}
        return jsonify({"ok": True,
                        "items": [{"token": k, "title": (v or {}).get("title")}
                                  for k, v in pend.items()]})
    except Exception:
        return jsonify({"ok": True, "items": []})


@app.get("/api/ui/theme")
def api_ui_theme():
    """智能体切换的主题（前端轮询后套用）。"""
    try:
        import json as _json
        f = config.DATA_DIR / "ui.json"
        if f.is_file():
            doc = _json.loads(f.read_text(encoding="utf-8")) or {}
            return jsonify({"ok": True, "theme": doc.get("theme") or ""})
    except Exception:
        pass
    return jsonify({"ok": True, "theme": ""})


@app.post("/api/agent/stop")
def api_agent_stop():
    return jsonify({"ok": True, "stopped": agent.stop()})


@app.post("/api/agent/clear")
def api_agent_clear():
    agent.clear()
    return jsonify({"ok": True})


# --------------------------------------------------------------------------
# 账号
# --------------------------------------------------------------------------
@app.get("/api/accounts")
def api_accounts():
    return jsonify({"ok": True, "accounts": _accounts_with_quota()})


@app.get("/api/accounts/duplicates")
def api_account_duplicates():
    """看看有没有"同一个号被记成多条"的情况。"""
    dups = store.find_duplicates()
    return jsonify({
        "ok": True,
        "count": len(dups),
        "groups": [
            {
                "nickname": d["nickname"],
                "count": d["count"],
                "ids": [a["id"] for a in d["accounts"]],
                "roles": [a.get("roles") for a in d["accounts"]],
            }
            for d in dups
        ],
    })


@app.post("/api/accounts/merge")
def api_account_merge():
    """合并同名账号（角色取并集，登录资料保留最全的那条）。"""
    payload = request.get_json(silent=True) or {}
    dry = bool(payload.get("dry_run"))
    try:
        reports = store.merge_duplicates(nickname=(payload.get("nickname") or "").strip(), dry_run=dry)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    return jsonify({"ok": True, "merged": reports, "count": len(reports), "dry_run": dry})


@app.post("/api/accounts/login")
def api_account_login():
    """新增账号。kind=publish 登录抖音创作者中心；kind=buyin 登录抖音电商百应。"""
    payload = request.get_json(silent=True) or {}
    kind = (payload.get("kind") or config.ROLE_PUBLISH).strip()
    if kind not in config.ROLES:
        return jsonify({"ok": False, "error": "不支持的类型：%s" % kind}), 400
    try:
        result = jobs.start_login(note=payload.get("note", ""), kind=kind)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    return jsonify({"ok": True, **result})


@app.patch("/api/accounts/<account_id>")
def api_account_update(account_id: str):
    payload = request.get_json(silent=True) or {}
    # ★ 兼容老前端发来的 display_name
    if "display_name" in payload and "nickname" not in payload:
        payload["nickname"] = payload.get("display_name")
    allowed = {"nickname", "note", "status", "roles"}
    fields = {k: v for k, v in payload.items() if k in allowed}
    if "roles" in fields:
        roles = [r for r in (fields["roles"] or []) if r in config.ROLES]
        if not roles:
            return jsonify({"ok": False, "error": "roles 不能为空"}), 400
        fields["roles"] = roles
    if not fields:
        return jsonify({"ok": False, "error": "没有可更新的字段"}), 400
    account = store.update_account(account_id, **fields)
    if account is None:
        return jsonify({"ok": False, "error": "账号不存在"}), 404
    return jsonify({"ok": True, "account": account})


@app.post("/api/accounts/<account_id>/roles/<role>")
def api_account_add_role(account_id: str, role: str):
    """
    给已有账号加一个角色 —— **并且真的用这个号去登录那个服务**。

    以前只贴了个角色标签，账号其实没登录过那个服务，
    一打开窗口就是未登录状态（用户反馈过）。
    现在：先贴标签，再启动登录任务，登录成功后角色才算真正可用。
    """
    if role not in config.ROLES:
        return jsonify({"ok": False, "error": "不支持的角色：%s" % role}), 400
    account = store.get_account(account_id)
    if account is None:
        return jsonify({"ok": False, "error": "账号不存在"}), 404

    roles = sorted(set(account.get("roles") or []) | {role})
    account = store.update_account(account_id, roles=roles)

    job = jobs.start_login_role(account_id, role)
    return jsonify({
        "ok": True,
        "account": account,
        "job": job,
        "message": "已加上「%s」，正在打开登录窗口，请在窗口里完成登录"
                   % config.ROLE_LABELS.get(role, role),
    })


@app.post("/api/accounts/<account_id>/check")
def api_account_check(account_id: str):
    """检测账号。带 role 时**按这个角色去检测**（多角色账号不用再一律查创作者中心）。"""
    payload = request.get_json(silent=True) or {}
    role = (payload.get("role") or request.args.get("role") or "").strip()
    job = jobs.start_check(account_id, role=role)
    if job is None:
        return jsonify({"ok": False, "error": "账号不存在"}), 404
    return jsonify({"ok": True, "job": job})


@app.post("/api/accounts/<account_id>/open")
def api_account_open(account_id: str):
    payload = request.get_json(silent=True) or {}
    job = jobs.start_open(account_id, role=(payload.get("role") or "").strip())
    if job is None:
        return jsonify({"ok": False, "error": "账号不存在"}), 404
    return jsonify({"ok": True, "job": job})


@app.delete("/api/accounts/<account_id>")
def api_account_delete(account_id: str):
    account = store.get_account(account_id)
    if account is None:
        return jsonify({"ok": False, "error": "账号不存在"}), 404
    if browsers.is_open(account_id):
        RUNNER.submit(browsers.close_context(account_id))
    ok = store.delete_account(account_id, remove_profile=True)
    return jsonify({"ok": ok})


# --------------------------------------------------------------------------
# 视频文件
# --------------------------------------------------------------------------
@app.post("/api/upload")
def api_upload():
    """上传素材：视频 / 图片（可多张）/ 文本文件。"""
    files = request.files.getlist("file") or request.files.getlist("files")
    if not files:
        single = request.files.get("file")
        files = [single] if single else []
    files = [f for f in files if f and f.filename]
    if not files:
        return jsonify({"ok": False, "error": "没有收到文件"}), 400

    config.ensure_dirs()
    saved = []
    for file in files:
        original = file.filename
        ext = Path(original).suffix.lower()
        kind = config.kind_of_ext(ext)
        if kind == "other":
            return jsonify(
                {
                    "ok": False,
                    "error": "不支持的格式 %s。支持：视频 %s；图片 %s；文本 %s"
                    % (
                        ext or "(无后缀)",
                        "/".join(sorted(config.ALLOWED_VIDEO_EXT)),
                        "/".join(sorted(config.ALLOWED_IMAGE_EXT)),
                        "/".join(sorted(config.ALLOWED_TEXT_EXT)),
                    ),
                }
            ), 400

        stored_name = "%s_%s%s" % (time.strftime("%Y%m%d_%H%M%S"), uuid.uuid4().hex[:6], ext)
        target = config.UPLOAD_DIR / stored_name
        file.save(str(target))
        size = target.stat().st_size

        item = {
            "name": stored_name,
            "original_name": original,
            "path": str(target),
            "rel_path": str(target.relative_to(config.ROOT)).replace("\\", "/"),
            "size": size,
            "size_text": _human(size),
            "kind": kind,
            "ext": ext,
        }

        # 文本文件直接把内容读出来，前端可一键填进正文
        if kind == "text":
            text = ""
            try:
                raw = target.read_bytes()[: 200 * 1024]
                for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
                    try:
                        text = raw.decode(enc)
                        break
                    except UnicodeDecodeError:
                        continue
                if not text:
                    text = raw.decode("utf-8", errors="replace")
            except Exception as exc:
                item["text_error"] = str(exc)
            item["text"] = text

        saved.append(item)

    return jsonify({"ok": True, "file": saved[0], "files": saved})


@app.get("/api/uploads")
def api_uploads():
    kind = (request.args.get("kind") or "").strip()
    source = (request.args.get("source") or media.SOURCE_UPLOAD).strip()
    if source not in media.SOURCES:
        source = media.SOURCE_UPLOAD
    items = media.list_media(kind=kind, source=source, limit=int(request.args.get("limit") or 60))
    return jsonify({"ok": True, "uploads": items})


@app.delete("/api/uploads/<path:name>")
def api_upload_delete(name: str):
    try:
        result = media.delete_media([name], source=media.SOURCE_ALL)
    except media.MediaError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    if not result["count"]:
        return jsonify({"ok": False, "error": "文件不存在"}), 404
    return jsonify({"ok": True, **result})


@app.post("/api/uploads/<path:name>/rename")
def api_upload_rename(name: str):
    payload = request.get_json(silent=True) or {}
    try:
        item = media.rename_media(name, payload.get("new_name") or "", source=media.SOURCE_ALL)
    except media.MediaError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "item": item})


@app.post("/api/media/import")
def api_media_import():
    """把公网地址的素材抓进素材库。"""
    payload = request.get_json(silent=True) or {}
    try:
        item = media.import_from_url(
            payload.get("url") or "",
            source=payload.get("source") or media.SOURCE_UPLOAD,
            name=payload.get("name") or "",
        )
    except media.MediaError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "item": item})


@app.get("/api/media")
def api_media_list():
    """素材库总览：uploads + gen 都能看。"""
    kind = (request.args.get("kind") or "").strip()
    source = (request.args.get("source") or media.SOURCE_ALL).strip()
    if source not in media.SOURCES:
        source = media.SOURCE_ALL
    return jsonify({"ok": True, "items": media.list_media(kind=kind, source=source, limit=200)})


@app.get("/api/uploads/<path:name>/text")
def api_upload_text(name: str):
    """读回已上传文本文件的内容（前端「最近上传」里点一下就能填进正文）。"""
    target = (config.UPLOAD_DIR / name).resolve()
    if config.UPLOAD_DIR.resolve() not in target.parents or not target.is_file():
        return jsonify({"ok": False, "error": "文件不存在"}), 404
    if config.kind_of_ext(target.suffix) != "text":
        return jsonify({"ok": False, "error": "不是文本文件"}), 400
    try:
        raw = target.read_bytes()[: 200 * 1024]
        text = ""
        for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not text:
            text = raw.decode("utf-8", errors="replace")
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    return jsonify({"ok": True, "text": text, "name": name})


# --------------------------------------------------------------------------
# 发布 / 停止
# --------------------------------------------------------------------------
@app.post("/api/publish")
def api_publish():
    payload = request.get_json(silent=True) or {}
    account_ids = payload.get("account_ids") or []
    if isinstance(account_ids, str):
        account_ids = [account_ids]

    post_type = (payload.get("post_type") or config.POST_VIDEO).strip()
    if post_type not in config.POST_TYPES:
        return jsonify({"ok": False, "error": "不支持的作品类型：%s" % post_type}), 400

    # 兼容旧的单文件字段 file，新前端传 files 列表
    raw_files = payload.get("files")
    if not raw_files:
        raw_files = [payload.get("file")] if payload.get("file") else []
    if isinstance(raw_files, str):
        raw_files = [raw_files]
    raw_files = [f for f in raw_files if f]

    # 文字作品允许不带文件
    if not raw_files and post_type != config.POST_TEXT:
        return jsonify({"ok": False, "error": "请先上传%s素材" % config.POST_TYPE_LABELS[post_type]}), 400

    file_paths = []
    for raw in raw_files:
        try:
            file_paths.append(_resolve_upload(raw))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    title = (payload.get("title") or "").strip()
    caption = (payload.get("caption") or "").strip()
    tags = payload.get("tags") or []
    if isinstance(tags, str):
        tags = tags.replace("，", ",").split(",")
    tags = [str(t).strip().lstrip("#") for t in tags if str(t).strip()]

    if not caption and not title:
        return jsonify({"ok": False, "error": "作品描述（正文）和标题至少要填一个"}), 400
    if not account_ids:
        return jsonify({"ok": False, "error": "请先选择要发布的账号"}), 400

    # 发布前先做类型校验，避免白开浏览器窗口
    if post_type == config.POST_VIDEO:
        if len(file_paths) != 1:
            return jsonify({"ok": False, "error": "视频作品需要且只能有 1 个视频文件"}), 400
    elif post_type == config.POST_IMAGE:
        if not (config.IMAGE_MIN <= len(file_paths) <= config.IMAGE_MAX):
            return jsonify(
                {
                    "ok": False,
                    "error": "图文作品需要 %d~%d 张图片，当前 %d 张"
                    % (config.IMAGE_MIN, config.IMAGE_MAX, len(file_paths)),
                }
            ), 400
    elif post_type == config.POST_TEXT and len(caption) > config.TEXT_MAX_CHARS:
        return jsonify(
            {"ok": False, "error": "正文 %d 字，超过抖音上限 %d 字" % (len(caption), config.TEXT_MAX_CHARS)}
        ), 400

    # 发布调度方式：parallel=多窗口并行，sequential=一个发完再发下一个
    mode = (payload.get("mode") or "").strip()
    if mode not in config.PUBLISH_MODES:
        mode = config.MODE_PARALLEL if payload.get("parallel", True) else config.MODE_SEQUENTIAL

    # 购物车：填了就给作品挂上这个商品
    cart = (payload.get("cart") or payload.get("cart_product") or "").strip()
    if cart and not cart.startswith("http"):
        return jsonify({"ok": False, "error": "购物车商品链接必须以 http 开头"}), 400

    # 封面：界面抽帧后传回来的是 (token 目录名, 文件名)，这里还原成真实路径
    cover = ""
    cover_name = (payload.get("cover") or "").strip()
    cover_token = (payload.get("cover_token") or "").strip()
    if cover_name and cover_token and ".." not in cover_token and ".." not in cover_name:
        cand = Path(config.TMP_DIR) / cover_token / cover_name
        if cand.is_file():
            cover = str(cand)
        else:
            return jsonify({"ok": False, "error": "封面候选图已过期，请重新点「抽帧选封面」"}), 400

    # 音乐：前端的 music_mode/music_keyword 和后端的 music/music_hot 都认
    _pub_music = norm_music(payload)
    try:
        result = jobs.start_publish(
            account_ids=account_ids,
            files=file_paths,
            post_type=post_type,
            title=title,
            caption=caption,
            tags=tags,
            mode=mode,
            cart=cart,
            cover=cover,
            **_pub_music,
            source="manual",
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    return jsonify({"ok": True, **result})


@app.post("/api/jobs/<job_id>/stop")
def api_job_stop(job_id: str):
    ok = jobs.stop(job_id)
    return jsonify({"ok": ok})


@app.post("/api/jobs/<job_id>/rerun")
def api_job_rerun(job_id: str):
    """重跑一个失败/已停止的工作台任务（只重跑它）。"""
    try:
        job = jobs.rerun_job(job_id)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "job": job})


@app.post("/api/stop-all")
def api_stop_all():
    count = jobs.stop_all()
    # 顺手把所有浏览器窗口关掉 —— 不然"停止"之后窗口还开着，
    # 页面上的脚本还在跑，用户会觉得"没停干净"
    try:
        from core.runner import RUNNER as _R

        _R.submit(browsers.close_all())
    except Exception:
        pass
    return jsonify({"ok": True, "stopped": count})


@app.get("/api/jobs/<job_id>")
def api_job_one(job_id: str):
    """单个任务（账号库检测/打开窗口时轮询用）—— 带完整日志。"""
    job = jobs.get(job_id)
    if job is None:
        return jsonify({"ok": False, "error": "任务不存在"}), 404
    return jsonify({"ok": True, "job": job.to_dict(with_logs=True)})


@app.get("/api/jobs")
def api_jobs():
    return jsonify({"ok": True, "jobs": jobs.list_jobs()})


@app.post("/api/jobs/clear-finished")
def api_jobs_clear():
    removed = jobs.clear_finished()
    return jsonify({"ok": True, "removed": removed})


# --------------------------------------------------------------------------
# 工具
# --------------------------------------------------------------------------
def _resolve_upload(raw_path: str) -> str:
    """只允许发布 uploads 目录里的文件，避免路径穿越。"""
    p = Path(raw_path)
    if not p.is_absolute():
        p = config.ROOT / p
    try:
        p = p.resolve()
    except Exception:
        raise ValueError("文件路径无效")

    upload_dir = config.UPLOAD_DIR.resolve()
    if p != upload_dir and upload_dir not in p.parents:
        raise ValueError("只能发布上传目录中的文件")
    if not p.is_file():
        raise ValueError("文件不存在：%s" % p)
    return str(p)


def _human(size: int) -> str:
    units = ["B", "KB", "MB", "GB"]
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return "%.1f %s" % (value, unit)
        value /= 1024
    return "%d B" % size


# --------------------------------------------------------------------------
# 生命周期
# --------------------------------------------------------------------------
_SHUTDOWN_DONE = {"v": False}


def _shutdown(reason: str = "") -> None:
    """
    退出清理：停任务 → **等**浏览器全部关掉 → 杀残留进程。

    ⚠ 以前这里写的是 RUNNER.submit(...) + sleep(0.5) ——
    submit 只是"排队"，0.5 秒根本不够它执行，进程就退了，
    所以浏览器从来没被真正关掉，用户看到"关掉软件后还在后台操控"。
    现在改成 RUNNER.run(...) **同步等它做完**（带超时兜底）。
    """
    if _SHUTDOWN_DONE["v"]:
        return
    _SHUTDOWN_DONE["v"] = True
    if reason:
        print(" 正在停止所有任务并关闭浏览器…（%s）" % reason)
    try:
        jobs.shutdown()
    except Exception:
        pass
    try:
        from core.runner import RUNNER as _R

        _R.run(browsers.shutdown(), timeout=25.0)
    except Exception as exc:
        print(" 关闭浏览器时出错：%s" % exc)
    # 再兜一次：不管上面成没成，把残留进程杀掉
    try:
        from core.browser import kill_leftover_browsers

        n = kill_leftover_browsers()
        if n:
            print(" 已清理 %d 个残留浏览器进程" % n)
    except Exception:
        pass


atexit.register(_shutdown)


def _install_signal_handlers() -> None:
    """收到 Ctrl+C / 被系统结束（taskkill / 关窗口）时也走一遍清理。"""
    import signal

    def _handler(signum, frame):
        _shutdown("收到退出信号 %s" % signum)
        raise SystemExit(0)

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _handler)
        except Exception:
            continue


def _start_ui_watchdog() -> None:
    """
    界面 3 分钟没动静 = 用户把窗口关了 -> 停任务 + 杀浏览器 + 退出。

    为什么需要：app.py 只是个 web 服务，关掉浏览器窗口不会让它退出，
    结果"软件关了、窗口还在自己开"（用户反馈的严重问题）。
    desktop.py 有自己的心跳退出，但**直接跑 app.py / exe 的用户没有**，
    所以把看门狗放进 app.py 本身，哪种启动方式都生效。

    不误杀的情况：
      · 界面还在开 -> 每 1 秒都会轮询 /api/state，idle 永远是 0
      · 从没连过界面（比如计划任务跑选品）-> 直接不启动看门狗
    """
    import threading as _th

    def _loop():
        import time as _t

        # 启动后先给 3 分钟宽带，避免界面还没起来就判死
        _t.sleep(45)
        while True:
            _t.sleep(10)
            try:
                if not _SEEN_ONCE["v"]:
                    continue                     # 从没连过界面，管不了
                idle = _t.time() - _LAST_SEEN["t"]
                if idle < 180:
                    continue
                print("[看门狗] 界面已 %d 秒没响应 -> 认为软件已关闭，正在退出…"
                      % int(idle))
                try:
                    jobs.shutdown(force=True)
                except Exception:
                    pass
                try:
                    from core.browser import kill_leftover_browsers
                    kill_leftover_browsers()
                except Exception:
                    pass
                try:
                    _shutdown("界面已关闭（看门狗）")
                except Exception:
                    pass
                import os as _os
                _os._exit(0)
            except Exception:
                continue

    _th.Thread(target=_loop, name="ui-watchdog", daemon=True).start()


def main() -> None:
    _install_signal_handlers()
    # ★ 界面关掉后自动退出（见 _start_ui_watchdog）
    try:
        if not os.getenv("DOUYIN_NO_UI_WATCH"):
            _start_ui_watchdog()
    except Exception:
        pass
    config.ensure_dirs()
    store.ensure_dirs()

    purged = store.purge_trash()
    accounts = store.list_accounts()
    trash = store.list_trash()
    print("=" * 62)
    print(" 抖音多账号自动发布台")
    print(" 账号库：%d 个已记录账号" % len(accounts))
    for acc in accounts:
        print("   - %s（%s）" % (acc["display_name"], acc["status_text"]))
    if trash:
        print(
            " 回收站：%d 份已删除账号的登录资料（保留 %d 天，可手动恢复）"
            % (len(trash), config.TRASH_KEEP_DAYS)
        )
        for t in trash[:5]:
            print("   ~ %s（%.1f MB）" % (t["name"], t["size_mb"]))
    if purged:
        print(" 已清理 %d 份过期登录资料" % purged)
    print(" 打开浏览器访问： http://%s:%d" % (config.HOST, config.PORT))
    print("=" * 62)

    app.run(
        host=config.HOST,
        port=config.PORT,
        debug=False,
        threaded=True,
        use_reloader=False,  # 必须关闭，否则会起第二个进程，浏览器/事件循环会乱
    )




# ==========================================================================
# 千川投放（独立功能，需求：三个页签 + 任务队列）
# ==========================================================================
@app.get("/api/qianchuan")
def api_qianchuan():
    """千川页数据：账号 + 任务列表 + 默认值。"""
    from core import qctask

    accs = _role_accounts(config.ROLE_QC)
    return jsonify({
        "ok": True,
        "accounts": accs,
        "tasks": qctask.list_tasks()[:100],
        "defaults": {
            "roi": getattr(config, "QC_ROI_DEFAULT", 99),
            "budget": getattr(config, "QC_BUDGET_DEFAULT", 300),
            "max_products": getattr(config, "QC_MAX_PRODUCTS", 30),
        },
    })


@app.post("/api/qianchuan/task")
def api_qianchuan_task():
    """新建投放任务。"""
    from core import qctask

    data = request.get_json(silent=True) or {}
    acc = (data.get("account_id") or "").strip()
    if not acc:
        return jsonify({"ok": False, "error": "请先选一个千川号"}), 400
    if store.get_account(acc) is None:
        return jsonify({"ok": False, "error": "千川号不存在"}), 404
    try:
        roi = float(data.get("roi") or 0)
    except Exception:
        roi = 0.0
    try:
        budget = float(data.get("budget") or 0)
    except Exception:
        budget = 0.0
    task = qctask.create(acc, roi=roi, budget=budget,
                         source=(data.get("source") or "manual"),
                         dry_run=bool(data.get("dry_run", True)))
    return jsonify({"ok": True, "task": task,
                    "message": "已提交投放任务（排队中）"})


@app.post("/api/qianchuan/task/<task_id>/stop")
def api_qianchuan_stop(task_id: str):
    from core import qctask

    ok = qctask.stop(task_id)
    return jsonify({"ok": ok, "message": "已请求停止" if ok else "这条任务不在运行"})


@app.post("/api/qianchuan/task/<task_id>/retry")
def api_qianchuan_retry(task_id: str):
    from core import qctask

    ok = qctask.retry(task_id)
    return jsonify({"ok": ok, "message": "已重新排队" if ok else "任务不存在"})


@app.get("/api/qianchuan/task/<task_id>")
def api_qianchuan_task_get(task_id: str):
    from core import qctask

    t = qctask.get(task_id)
    if not t:
        return jsonify({"ok": False, "error": "任务不存在"}), 404
    return jsonify({"ok": True, "task": t})


@app.get("/api/qianchuan/media")
def api_qianchuan_media():
    """素材库里的视频（给「从素材库选」用）。"""
    out = []
    try:
        up = config.UPLOAD_DIR
        if up.is_dir():
            for f in sorted(up.glob("*.mp4"), key=lambda x: -x.stat().st_mtime)[:60]:
                out.append({"name": f.name, "size_mb": round(f.stat().st_size / 1048576, 1),
                            "mtime": time.strftime("%m-%d %H:%M",
                                                   time.localtime(f.stat().st_mtime))})
    except Exception:
        pass
    return jsonify({"ok": True, "media": out})




# ==========================================================================
# 千川「点击录制 / 回放」—— 用户亲自演示一遍，程序记住顺序
# ==========================================================================
@app.post("/api/qianchuan/record/start")
def api_qc_record_start():
    from core import qc_record

    data = request.get_json(silent=True) or {}
    acc = (data.get("account_id") or "").strip()
    if not acc:
        return jsonify({"ok": False, "error": "请先选一个千川号"}), 400
    try:
        # ★ 之前点过「强制停止」会留下硬闸，录制就开不了窗口 —— 先解开
        try:
            browsers.unblock()
        except Exception:
            pass
        res = qc_record.RECORDER.start(acc, browsers)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    return jsonify(res)


@app.post("/api/qianchuan/record/stop")
def api_qc_record_stop():
    from core import qc_record

    return jsonify(qc_record.RECORDER.stop())


@app.get("/api/qianchuan/record/status")
def api_qc_record_status():
    from core import qc_record

    d = qc_record.RECORDER.status()
    d["saved"] = len(qc_record.load_steps())
    return jsonify({"ok": True, **d})


@app.post("/api/qianchuan/replay")
def api_qc_replay():
    """用录下来的步骤跑一遍（调试用）。"""
    from core import qc_record

    data = request.get_json(silent=True) or {}
    acc = (data.get("account_id") or "").strip()
    steps = qc_record.load_steps()
    if not steps:
        return jsonify({"ok": False, "error": "还没有录制步骤"}), 400
    if not acc:
        return jsonify({"ok": False, "error": "请先选一个千川号"}), 400

    def _run():
        import asyncio as _a

        from core.runner import RUNNER

        async def _go():
            ctx, page = await browsers.open_context(acc)
            try:
                await page.goto(config.QC_HOME, wait_until="domcontentloaded",
                                timeout=60_000)
                await _a.sleep(3)
                n = await qc_record.replay(page, steps,
                                           log=lambda m: print("[回放] " + m))
                return n
            finally:
                await browsers.close_context(acc)

        try:
            RUNNER.run(_go(), timeout=900)
        except Exception as exc:
            print("[回放] 失败：%s" % exc)

    import threading
    threading.Thread(target=_run, name="qc-replay", daemon=True).start()
    return jsonify({"ok": True, "message": "开始回放 %d 步" % len(steps)})




@app.post("/api/qianchuan/task/<task_id>/delete")
def api_qc_task_delete(task_id: str):
    from core import qctask

    ok = qctask.delete(task_id)
    return jsonify({"ok": ok, "message": "已删除" if ok else "删不掉（可能正在运行）"})


@app.post("/api/qianchuan/tasks/clear")
def api_qc_tasks_clear():
    from core import qctask

    n = qctask.clear_finished()
    return jsonify({"ok": True, "removed": n,
                    "message": "已清空 %d 条记录" % n})




@app.get("/api/qianchuan/big")
def api_qc_big_state():
    """大千川号页面：账号列表 + 每个大千川号下挂的小千川号。"""
    from core import qc_big

    accs = store.list_accounts(role=config.ROLE_QC_BIG)
    out = []
    small_of = {}
    for acc in accs:
        item = dict(acc)
        item["small"] = qc_big.list_small_of(acc["id"])
        small_of[acc["id"]] = item["small"]
        out.append(item)
    return jsonify({"ok": True, "accounts": out, "small_of": small_of,
                    "max": int(getattr(config, "QC_BIG_MAX_SMALL", 30) or 30)})


@app.post("/api/qianchuan/big/small")
def api_qc_big_add_small():
    """给大千川号添加小千川号（抖音号ID + 达人合作码）。"""
    from core import qc_big

    data = request.get_json(silent=True) or {}
    big_id = (data.get("big_account_id") or "").strip()
    douyin_id = (data.get("douyin_id") or "").strip()
    coop = (data.get("coop_code") or "").strip()
    if not big_id:
        return jsonify({"ok": False, "error": "没选大千川号"}), 400
    if not douyin_id or not coop:
        return jsonify({"ok": False,
                        "error": "抖音号和达人合作码都要填"}), 400
    if len(qc_big.list_small_of(big_id)) >= int(
            getattr(config, "QC_BIG_MAX_SMALL", 30) or 30):
        return jsonify({"ok": False, "error": "最多只能挂 %d 个小千川号"
                        % int(getattr(config, "QC_BIG_MAX_SMALL", 30) or 30)}), 400
    try:
        res = jobs.start_qc_big_add(big_id, douyin_id, coop)
        return jsonify({"ok": True, "job": res,
                        "message": "已开始自动添加，进度看运行日志"})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)[:120]}), 400


@app.post("/api/qianchuan/big/small/remove")
def api_qc_big_remove_small():
    from core import qc_big

    data = request.get_json(silent=True) or {}
    big_id = (data.get("big_account_id") or "").strip()
    nick = (data.get("nickname") or "").strip()
    did = (data.get("douyin_id") or "").strip()
    ok = qc_big.remove_small_record(big_id, nick, did)
    return jsonify({"ok": ok, "message": "已移除" if ok else "没找到这条"})


@app.post("/api/qianchuan/big/order")
def api_qc_big_order():
    from core import qc_big

    data = request.get_json(silent=True) or {}
    big_id = (data.get("big_account_id") or "").strip()
    names = data.get("names") or []
    ok = qc_big.set_order(big_id, [str(x) for x in names])
    return jsonify({"ok": ok, "message": "顺序已保存" if ok else "没改动"})


@app.post("/api/qianchuan/big/run")
def api_qc_big_run():
    """
    大千川号投放：按**顺序**逐个给小千川号投放（一次只投一个）。
    """
    from core import qc_big, qctask

    data = request.get_json(silent=True) or {}
    big_id = (data.get("big_account_id") or "").strip()
    names = [str(x).strip() for x in (data.get("nicknames") or []) if str(x).strip()]
    roi = float(data.get("roi") or config.QC_ROI_DEFAULT)
    budget = float(data.get("budget") or config.QC_BUDGET_DEFAULT)
    if not big_id:
        return jsonify({"ok": False, "error": "没选大千川号"}), 400
    if not names:
        return jsonify({"ok": False, "error": "没选要投放的小千川号"}), 400
    have = {str(x.get("nickname") or ""): x for x in qc_big.list_small_of(big_id)}
    tasks = []
    for nick in names:
        info = have.get(nick) or {}
        try:
            tk = qctask.create(big_id, roi=roi, budget=budget, source="big",
                               kind="big", small_nickname=nick,
                               small_douyin_id=str(info.get("douyin_id") or ""))
            tasks.append(tk)
        except Exception as exc:
            tasks.append({"error": str(exc)[:80]})
    return jsonify({"ok": True, "tasks": tasks,
                    "message": "已排队 %d 个投放任务（按顺序执行）"
                               % len([x for x in tasks if x.get("id")])})




@app.post("/api/qianchuan/api/test")
def api_qc_api_test():
    """测试千川 API 能不能用（换 Token + 读账户信息）。"""
    from core import oceanengine

    try:
        info = oceanengine.test_connection()
        return jsonify({"ok": bool(info.get("ok")), **info})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)[:200]}), 400



    from core import targets as _tg
    return jsonify({"ok": True, "items": _tg.list_targets()})







@app.get("/api/pickcart/targets")
def api_pickcart_targets():
    from core import targets as _tg
    return jsonify({"ok": True, "items": _tg.list_merged()})


@app.post("/api/pickcart/targets/add")
def api_pickcart_targets_add():
    from core import targets as _tg
    data = request.get_json(silent=True) or {}
    try:
        it = _tg.add_target(str(data.get("handle") or "").strip())
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "item": it})


@app.post("/api/pickcart/targets/delete")
def api_pickcart_targets_delete():
    from core import targets as _tg
    data = request.get_json(silent=True) or {}
    ok = _tg.remove_target(str(data.get("handle") or "").strip())
    return jsonify({"ok": bool(ok)})

@app.post("/api/reviews/<rid>/fields")
def api_review_fields(rid):
    """保存卡片上选的发布号 / 文案库 / 标签库（刷新后不丢）。"""
    from core import review as _rv
    data = request.get_json(silent=True) or {}
    kw = {}
    for k in ("publish_id", "caption_lib", "tag_lib"):
        if k in data:
            kw[k] = str(data.get(k) or "")
    if not kw:
        return jsonify({"ok": False, "error": "没有要保存的字段"}), 400
    _rv.set_fields(rid, **kw)
    return jsonify({"ok": True})


@app.get("/api/reviews")
def api_reviews():
    from core import review as _rv
    from core import store as _st
    pubs = []
    try:
        for a in (_st.list_accounts(role="publish") or []):
            pubs.append({"id": a.get("id"), "name": a.get("display_name") or a.get("id")})
    except Exception:
        pubs = []
    # ★ 2026-11-17（工作台）：?publish_id=xxx 只看这个发布账号的
    pid = str(request.args.get("publish_id") or "").strip()
    items = _rv.list_items(publish_id=pid) if pid else _rv.list_items()
    counts = {}
    try:
        counts = _rv.counts_by_publish()
    except Exception:
        counts = {}
    return jsonify({"ok": True, "items": items, "pubs": pubs, "counts": counts})


@app.get("/api/reviews/<rid>/video")
def api_review_video(rid):
    from core import review as _rv
    it = _rv.get(rid)
    if not it:
        return jsonify({"ok": False, "error": "没有这条"}), 404
    v = Path(str(it.get("video") or ""))
    if not v.is_file():
        return jsonify({"ok": False, "error": "视频文件不见了"}), 404
    return send_file(str(v), conditional=True)


@app.post("/api/reviews/<rid>/publish")
def api_review_publish(rid):
    from core import review as _rv
    from core import store as _st
    it = _rv.get(rid)
    if not it:
        return jsonify({"ok": False, "error": "这条已经不在审核台里了"}), 404
    data = request.get_json(silent=True) or {}
    pid = str(data.get("publish_id") or it.get("publish_id") or "").strip()
    if not pid:
        return jsonify({"ok": False, "error": "先选一个发布号"}), 400
    at_ts = 0.0
    hh = data.get("hour")
    mm = data.get("minute")
    if hh is not None and str(hh).strip() != "":
        try:
            import datetime as _dt
            h = max(0, min(23, int(hh)))
            m = max(0, min(59, int(mm or 0)))
            now = _dt.datetime.now()
            target = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if target <= now:
                target += _dt.timedelta(days=1)
            at_ts = target.timestamp()
        except Exception:
            at_ts = 0.0
    # ★ 记录这条卡片选的文案库 / 标签库
    try:
        _cl = str(data.get("caption_lib") or "").strip()
        _tl = str(data.get("tag_lib") or "").strip()
        if _cl or _tl:
            _rv.set_fields(rid, caption_lib=_cl, tag_lib=_tl)
    except Exception:
        pass
    try:
        res = jobs.start_review_publish(rid, at_ts, pid, source="review",
                                       delete_after=bool(data.get("delete_after")))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "job": res.get("job"), "at": at_ts,
                    "publish_id": pid})

@app.post("/api/reviews/<rid>/cancel")
def api_review_cancel(rid):
    from core import review as _rv
    stopped = 0
    try:
        stopped = jobs.stop_review_card(rid)
    except Exception:
        stopped = 0
    ok = _rv.remove(rid)
    return jsonify({"ok": bool(ok), "stopped": stopped})


@app.post("/api/qianchuan/perm")
def api_qianchuan_perm():
    """大千川号：按抖音号昵称申请「商品全域投放权限」。"""
    data = request.get_json(silent=True) or {}
    acc = (data.get("account_id") or "").strip()
    if not acc:
        return jsonify({"ok": False, "error": "先选一个大千川号"}), 400
    try:
        res = jobs.start_qc_perm({"account_id": acc,
                                  "nickname": (data.get("nickname") or "").strip()})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "job": res.get("job"),
                    "message": "已开始申请权限"})


@app.post("/api/reviews/<rid>/publish/<int:idx>/delete")
def api_review_publish_delete(rid, idx):
    """删掉这条「发到某个号」的定时/排队任务（视频保留）。"""
    from core import review as _rv
    ent = _rv.get_publish(rid, idx)
    if not ent:
        return jsonify({"ok": False, "error": "没有这条发布任务"}), 404
    stopped = 0
    jid = str(ent.get("job_id") or "")
    if jid:
        try:
            j = jobs.get(jid)
            if j and str(getattr(j, "status", "")) in ("pending", "running"):
                j.cancel.set()
                stopped = 1
        except Exception:
            pass
    ok = _rv.remove_publish(rid, idx)
    return jsonify({"ok": bool(ok), "stopped": stopped})


@app.get("/api/accounts/cart-limit")
def api_accounts_cart_limit():
    """哪些发布号的购物车额度已经用完（发布时被平台拦下的）。"""
    out = []
    try:
        for a in (store.list_accounts(role=config.ROLE_PUBLISH) or []):
            if a.get("cart_limit"):
                out.append({"id": a.get("id"),
                            "name": a.get("display_name") or a.get("id"),
                            "text": a.get("cart_limit_text") or "",
                            "at": a.get("cart_limit_at") or 0})
    except Exception:
        pass
    return jsonify({"ok": True, "accounts": out})


@app.post("/api/accounts/<aid>/cart-limit/clear")
def api_accounts_cart_limit_clear(aid):
    """手动清掉「购物车限额」标识（额度恢复了就点一下）。"""
    try:
        store.update_account(aid, cart_limit=False, cart_limit_text="",
                             cart_limit_at=0)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True})


@app.get("/api/qc/groups")
def api_qc_groups():
    from core import qcgroups
    return jsonify({"ok": True, "items": qcgroups.list_groups(),
                    "targets": qcgroups.list_targets()})


@app.post("/api/qc/groups")
def api_qc_groups_add():
    from core import qcgroups
    from core import store
    data = request.get_json(silent=True) or {}
    acc = str(data.get("qc_account_id") or "").strip()
    if not acc:
        return jsonify({"ok": False, "error": "先选一个千川号"}), 400
    a = store.get_account(acc) or {}
    try:
        it = qcgroups.add_group(acc, a.get("display_name") or "",
                                str(data.get("target_nickname") or "").strip(),
                                str(data.get("target_douyin_id") or "").strip(),
                                float(data.get("roi") or 0),
                                float(data.get("budget") or 0),
                                int(data.get("count") or 1))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    _nm = str(data.get("name") or "").strip()
    if _nm:
        it = qcgroups.update_group(it["id"], name=_nm) or it
    return jsonify({"ok": True, "item": it})


@app.post("/api/qc/groups/<gid>/update")
def api_qc_groups_update(gid):
    from core import qcgroups
    data = request.get_json(silent=True) or {}
    kw = {}
    for k in ("name", "qc_account_id", "qc_name", "target_nickname", "target_douyin_id"):
        if k in data:
            kw[k] = str(data.get(k) or "").strip()
    if "count" in data:
        try:
            kw["count"] = max(1, min(50, int(data.get("count") or 1)))
        except Exception:
            pass
    for k in ("roi", "budget"):
        if k in data:
            try:
                kw[k] = float(data.get(k) or 0)
            except Exception:
                pass
    it = qcgroups.update_group(gid, **kw)
    if not it:
        return jsonify({"ok": False, "error": "分组不存在"}), 404
    return jsonify({"ok": True, "item": it})


@app.post("/api/qc/groups/<gid>/delete")
def api_qc_groups_delete(gid):
    from core import qcgroups
    return jsonify({"ok": qcgroups.remove_group(gid)})


@app.post("/api/qc/groups/<gid>/run")
def api_qc_groups_run(gid):
    from core import qcgroups, qctask
    it = qcgroups.get_group(gid)
    if not it:
        return jsonify({"ok": False, "error": "分组不存在"}), 404
    if not it.get("qc_account_id"):
        return jsonify({"ok": False, "error": "这组没选千川号"}), 400
    try:
        task = qctask.create(it["qc_account_id"],
                             roi=float(it.get("roi") or 0),
                             budget=float(it.get("budget") or 0),
                             source="qcgroup",
                             kind="small",
                             small_nickname=str(it.get("target_nickname") or ""),
                             small_douyin_id=str(it.get("target_douyin_id") or ""),
                             count=int(it.get("count") or 1))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "task": task, "message": "已开始投放"})


@app.get("/api/qc/targets")
def api_qc_targets():
    from core import qcgroups
    return jsonify({"ok": True, "items": qcgroups.list_targets()})


@app.post("/api/qc/targets")
def api_qc_targets_add():
    from core import qcgroups
    data = request.get_json(silent=True) or {}
    try:
        it = qcgroups.add_target(str(data.get("nickname") or ""),
                                 str(data.get("douyin_id") or ""))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "item": it})


@app.post("/api/qc/targets/delete")
def api_qc_targets_delete():
    from core import qcgroups
    data = request.get_json(silent=True) or {}
    ok = qcgroups.remove_target(str(data.get("nickname") or ""),
                                str(data.get("douyin_id") or ""))
    return jsonify({"ok": bool(ok)})


@app.post("/api/qc/authorize")
def api_qc_authorize():
    """给千川号添加抖音号授权（抖音号 + 达人合作码）。"""
    data = request.get_json(silent=True) or {}
    acc = str(data.get("account_id") or "").strip()
    did = str(data.get("douyin_id") or "").strip()
    if not acc:
        return jsonify({"ok": False, "error": "先选一个千川号"}), 400
    if not did:
        return jsonify({"ok": False, "error": "抖音号不能为空"}), 400
    try:
        res = jobs.start_qc_authorize({"account_id": acc, "douyin_id": did,
                                       "coop_code": str(data.get("coop_code") or ""),
                                       "nickname": str(data.get("nickname") or "")})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "job": res.get("job"), "message": "已开始授权"})


@app.get("/api/libraries")
def api_libraries():
    """文案库 / 标签库列表。"""
    from core import library as _lib
    return jsonify({"ok": True,
                    "captions": _lib.list_captions(),
                    "tags": _lib.list_tags()})


# ==========================================================================
# 工作台（2026-11-17）
#   全局固定预设 + 发布账号引用 + 选品池子 + 每账号独立审核台
# ==========================================================================
def _wb_accounts_public():
    """工作台左列：只要发布账号（头像 + 昵称 + 状态 + 待审数）。"""
    from core import review as _rv

    counts = {}
    try:
        counts = _rv.counts_by_publish()
    except Exception:
        counts = {}
    out = []
    try:
        accs = store.list_accounts(role="publish") or []
    except Exception:
        accs = []
    for a in accs:
        aid = str(a.get("id") or "")
        out.append({
            "id": aid,
            "name": a.get("display_name") or a.get("nickname") or aid,
            "avatar_url": a.get("avatar_url") or "",
            "status": a.get("status") or "",
            "status_text": a.get("status_text") or "",
            "review_count": int(counts.get(aid) or 0),
        })
    return out


def _wb_pools_public(limit: int = 50):
    from core import pickcart as _pc

    out = []
    for s in (_pc.list_sets(limit=limit) or []):
        meta = s.get("meta") or {}
        out.append({
            "id": s.get("id"),
            "title": s.get("title") or s.get("id"),
            "count": s.get("count") or 0,
            "created_at": s.get("created_at") or "",
            "source": meta.get("source") or "",
            "keyword": meta.get("keyword") or "",
            "price_min": meta.get("price_min") or 0,
            "price_max": meta.get("price_max") or 0,
            "sales_min": meta.get("sales_min") or 0,
            "approx": bool(meta.get("approx")),
        })
    return out


@app.get("/api/workbench")
def api_workbench_state():
    """工作台整页状态：账号 / 预设 / 引用 / 池子 / 设置 / 库。"""
    from core import library as _lib
    from core import targets as _tg
    from core import workbench as _wb

    try:
        presets = _wb.list_presets()
    except Exception:
        presets = []
    try:
        refs = _wb.refs()
    except Exception:
        refs = {}
    # ★ 每个预设被几个账号引用（卡片上显示，删除前提示影响面）
    try:
        _rc = _wb.ref_counts()
        presets = [dict(p, ref_count=_rc.get(str(p.get("id")), 0))
                   for p in (presets or [])]
    except Exception:
        pass
    st = {}
    try:
        st = _wb.settings()
    except Exception:
        pass
    try:
        sel = _wb.sel_all()
    except Exception:
        sel = {}
    buyins = []
    try:
        buyins = [{"id": a.get("id"),
                   "name": a.get("display_name") or a.get("id"),
                   "status": a.get("status") or ""}
                  for a in (store.list_accounts(role="buyin") or [])]
    except Exception:
        pass
    running = []
    try:
        running = [j.to_dict(with_logs=False) for j in jobs.running_jobs()
                   if str(getattr(j, "kind", "")) in
                   ("workbench", "wb_pick", "wb_probe")]
    except Exception:
        pass
    return jsonify({
        "ok": True,
        "accounts": _wb_accounts_public(),
        "presets": presets,
        "refs": refs,
        "settings": st,
        "sel": sel,
        "pools": _wb_pools_public(),
        "buyins": buyins,
        "captions": _lib.list_captions(),
        "tags": _lib.list_tags(),
        "targets": _tg.list_merged(),
        "running": running,
        "global_checked": _wb.global_checked(),
    })


@app.get("/api/workbench/pool")
def api_workbench_pool():
    """某个池子的商品（带勾选状态）。"""
    from core import pickcart as _pc
    from core import workbench as _wb

    pid = str(request.args.get("id") or "").strip()
    aid = str(request.args.get("account_id") or "").strip()
    doc = _pc.get(pid) if pid else None
    if not doc:
        return jsonify({"ok": False, "error": "找不到这个池子"}), 404
    items = []
    for i, it in enumerate(doc.get("items") or []):
        rec = dict(it)
        rec["key"] = jobs._wb_item_key(rec, i)
        rec["index"] = i
        items.append(rec)
    try:
        checked = _wb.effective_checked(aid, pid)
    except Exception:
        checked = []
    if not checked:
        checked = [x["key"] for x in items]
    return jsonify({"ok": True, "set": {"id": doc.get("id"),
                                        "title": doc.get("title"),
                                        "meta": doc.get("meta") or {}},
                    "items": items, "checked": checked})


@app.post("/api/workbench/select")
def api_workbench_select():
    """切换当前池子 / 保存商品勾选。"""
    from core import workbench as _wb

    data = request.get_json(silent=True) or {}
    aid = str(data.get("account_id") or "").strip()
    pool = data.get("pool")
    checked = data.get("checked")
    try:
        st = _wb.settings()
        scope = str(st.get("selection_scope") or "global")
        if pool is not None:
            _wb.set_sel(aid, pool=str(pool))
        if checked is not None:
            keys = [str(x) for x in (checked or [])]
            if scope == "account" and aid:
                _wb.set_sel(aid, checked=keys)
            else:
                _wb.set_global_checked(keys)
        return jsonify({"ok": True, "sel": _wb.sel_of(aid),
                        "global_checked": _wb.global_checked()})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/api/workbench/settings")
def api_workbench_settings():
    """工作台设置：并发数 / 全局 or 每账号一份 / 是否跑全部预设 / 公用百应号。"""
    from core import workbench as _wb

    data = request.get_json(silent=True) or {}
    kw = {}
    if "max_concurrent" in data:
        try:
            kw["max_concurrent"] = max(0, int(data.get("max_concurrent") or 0))
        except Exception:
            kw["max_concurrent"] = 0
    if "selection_scope" in data:
        v = str(data.get("selection_scope") or "global")
        kw["selection_scope"] = v if v in ("global", "account") else "global"
    if "run_all_presets" in data:
        kw["run_all_presets"] = bool(data.get("run_all_presets"))
    if "buyin_account_id" in data:
        kw["buyin_account_id"] = str(data.get("buyin_account_id") or "").strip()
    try:
        st = _wb.save_settings(kw)
        return jsonify({"ok": True, "settings": st})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/api/workbench/preset")
def api_workbench_preset_save():
    """新建 / 修改全局预设。"""
    from core import workbench as _wb

    data = request.get_json(silent=True) or {}
    try:
        rec = _wb.save_preset(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    # 新建时自动引用到当前发布账号
    aid = str(data.get("account_id") or "").strip()
    if aid and rec.get("_created"):
        try:
            _wb.add_ref(aid, rec.get("id"))
        except Exception:
            pass
    return jsonify({"ok": True, "preset": rec})


@app.post("/api/workbench/preset/<pid>/delete")
def api_workbench_preset_delete(pid):
    from core import workbench as _wb

    ok = _wb.delete_preset(pid)
    return jsonify({"ok": bool(ok)})


@app.post("/api/workbench/preset/<pid>/duplicate")
def api_workbench_preset_duplicate(pid):
    """复制一个全局预设（做变体用）。"""
    from core import workbench as _wb

    data = request.get_json(silent=True) or {}
    try:
        rec = _wb.duplicate_preset(
            pid, str(data.get("name") or ""),
            str(data.get("account_id") or ""))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "preset": rec})


@app.post("/api/workbench/ref")
def api_workbench_ref():
    """账号引用哪些全局预设。"""
    from core import workbench as _wb

    data = request.get_json(silent=True) or {}
    aid = str(data.get("account_id") or "").strip()
    if not aid:
        return jsonify({"ok": False, "error": "缺少发布账号"}), 400
    if isinstance(data.get("preset_ids"), list):
        got = _wb.set_refs(aid, [str(x) for x in data["preset_ids"]])
    elif data.get("add"):
        got = _wb.add_ref(aid, str(data["add"]))
    elif data.get("remove"):
        got = _wb.remove_ref(aid, str(data["remove"]))
    else:
        got = _wb.refs_of(aid)
    return jsonify({"ok": True, "refs": got,
                    "presets": _wb.presets_of(aid)})


@app.post("/api/workbench/pool/rename")
def api_workbench_pool_rename():
    from core import pickcart as _pc

    data = request.get_json(silent=True) or {}
    ok = _pc.rename(str(data.get("id") or ""), str(data.get("title") or ""))
    return jsonify({"ok": bool(ok)})


@app.post("/api/workbench/probe")
def api_workbench_probe():
    """采集百应 material_list 的请求体（自动抓取前点一次）。"""
    data = request.get_json(silent=True) or {}
    try:
        job = jobs.start_workbench_probe(data, source="workbench")
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "job": job})


@app.post("/api/workbench/pick")
def api_workbench_pick():
    """选品区抓取：mode=api 自动抓取；mode=cart 走选品车。"""
    data = request.get_json(silent=True) or {}
    mode = str(data.get("mode") or "api")
    try:
        if mode == "cart":
            res = jobs.start_pickcart_scrape({
                "buyin_account_id": (data.get("buyin_account_id") or "").strip(),
                "limit": data.get("count") or 10,
            }, source="workbench")
            return jsonify({"ok": True, "job": res, "mode": "cart"})
        job = jobs.start_workbench_pick({
            "keyword": (data.get("keyword") or "").strip(),
            "count": data.get("count") or 20,
            "price_min": data.get("price_min") or 0,
            "price_max": data.get("price_max") or 0,
            "sales_min": data.get("sales_min") or 0,
            "buyin_account_id": (data.get("buyin_account_id") or "").strip(),
        }, source="workbench")
        return jsonify({"ok": True, "job": job, "mode": "api"})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/api/workbench/preflight")
def api_workbench_preflight():
    """开始工作前预检：要几个任务、豆包/抖音号够不够。"""
    data = request.get_json(silent=True) or {}
    try:
        plan = jobs._wb_plan(data)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc),
                        "errors": [str(exc)], "warnings": [],
                        "tasks": []}), 400
    tasks = []
    for t in plan.get("tasks") or []:
        tasks.append({
            "account_id": t.get("account_id"),
            "account_name": t.get("account_name"),
            "preset_id": t.get("preset_id"),
            "preset_name": t.get("preset_name"),
            "count": t.get("count"),
            "count_eff": t.get("count_eff"),
            "pool_title": t.get("pool_title"),
            "doubao_name": t.get("doubao_name"),
            "douyin_name": t.get("douyin_name"),
        })
    _errs = plan.get("errors") or []
    return jsonify({
        "ok": bool(plan.get("ok")),
        # ★ 失败时也给 error（前端/自检都靠它显示原因）
        "error": "；".join(_errs),
        "errors": _errs,
        "warnings": plan.get("warnings") or [],
        "tasks": tasks,
        "task_n": plan.get("task_n") or 0,
        "need_doubao": plan.get("need_doubao") or 0,
        "free_doubao": plan.get("free_doubao") or 0,
        "need_gen": plan.get("need_gen") or 0,
        "free_gen": plan.get("free_gen") or 0,
        "need_douyin": plan.get("need_douyin") or 0,
        "free_douyin": plan.get("free_douyin") or 0,
        "run_all": bool(plan.get("run_all")),
        "scope": plan.get("scope") or "global",
    })


@app.post("/api/workbench/run")
def api_workbench_run():
    """一键工作。"""
    data = request.get_json(silent=True) or {}
    try:
        res = jobs.start_workbench_run(data, source="workbench")
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "jobs": res.get("jobs") or [],
                    "task_n": res.get("task_n") or 0,
                    "warnings": res.get("warnings") or [],
                    "message": res.get("message") or "已开始"})


if __name__ == "__main__":
    main()


# --------------------------------------------------------------------------
# 启动时自动把同名账号合并掉（同一个号被记成多条是历史遗留，自动修好省得用户手动）
# --------------------------------------------------------------------------
def _auto_merge_on_start() -> None:
    try:
        reports = store.merge_duplicates()
        for r in reports:
            print("[启动自动合并] %s：合并了 %d 条 -> 角色 %s"
                  % (r["nickname"], len(r["dropped"]) + 1, r["role_text"]))
    except Exception as exc:
        print("[启动自动合并] 跳过：%s" % exc)


try:
    _auto_merge_on_start()
except Exception:
    pass



