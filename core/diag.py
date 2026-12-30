# -*- coding: utf-8 -*-
"""
一键诊断包 —— 把定位问题需要的东西全部打包成一个 zip。

包含：
  version.txt        版本号、通道、维护者模式
  system.txt         系统/CPU/内存/Python/浏览器
  settings.json      **脱敏后**的设置（API Key 只留前后各4位）
  accounts.json      账号概况（昵称/角色/状态；**不含 cookie、不含 profile**）
  jobs.json          任务列表与最近日志
  logs/              最近的日志文件
  screenshots/       每个打开着的浏览器页面截图
  dom/              每个页面的 DOM 快照（截断，用于修选择器）
  errors.txt         最近的异常堆栈

脱敏规则：任何键名里含 key/secret/token/password/cookie 的，一律打码。
"""

from __future__ import annotations

import json
import os
import platform
import re
import sys
import time
import traceback
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

SECRET_HINT = re.compile(r"(key|secret|token|password|passwd|cookie|auth)", re.I)


def _mask(value: str, keep: int = 4) -> str:
    """保留前后各 keep 位，中间打码。太短就全打码。"""
    v = str(value or "")
    if not v:
        return ""
    if len(v) <= keep * 2:
        return "*" * len(v)
    return v[:keep] + "*" * 8 + v[-keep:]


def sanitize(obj: Any, depth: int = 0) -> Any:
    """递归脱敏。键名像密钥的就打码，值像长 token 的也打码。"""
    if depth > 8:
        return "..."
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if SECRET_HINT.search(str(k)) and not isinstance(v, (dict, list)):
                out[k] = _mask(v) if v else ""
            else:
                out[k] = sanitize(v, depth + 1)
        return out
    if isinstance(obj, list):
        return [sanitize(x, depth + 1) for x in obj[:200]]
    if isinstance(obj, str):
        # 像是密钥的长串（32 位以上、无空格）也打码
        if len(obj) >= 32 and " " not in obj and re.fullmatch(r"[A-Za-z0-9_\-\.]+", obj):
            return _mask(obj)
        return obj
    return obj


def _version_txt() -> str:
    from core import updater

    return "\n".join([
        "版本号      : v%s" % updater.current_version(),
        "更新通道    : %s" % getattr(config, "UPDATE_CHANNEL", ""),
        "维护者模式  : %s" % getattr(config, "IS_MAINTAINER", False),
        "更新服务器  : %s" % json.dumps(getattr(config, "UPDATE_SERVERS", {}), ensure_ascii=False),
        "打包运行    : %s" % bool(getattr(sys, "frozen", False)),
        "生成时间    : %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
    ])


def _system_txt() -> str:
    lines = [
        "系统        : %s %s (%s)" % (platform.system(), platform.release(), platform.version()),
        "机器        : %s" % platform.machine(),
        "处理器      : %s" % (platform.processor() or "?"),
        "Python      : %s" % sys.version.split()[0],
        "可执行文件  : %s" % sys.executable,
        "程序目录    : %s" % (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
                              else config.ROOT),
        "工作目录    : %s" % os.getcwd(),
        "进程号      : %s" % os.getpid(),
    ]
    try:
        import shutil

        total, used, free = shutil.disk_usage(str(config.ROOT))
        lines.append("磁盘        : 总 %.1f GB / 已用 %.1f GB / 可用 %.1f GB"
                     % (total / 2**30, used / 2**30, free / 2**30))
    except Exception:
        pass
    try:
        import playwright

        lines.append("Playwright  : %s" % getattr(playwright, "__version__", "?"))
    except Exception:
        lines.append("Playwright  : (未安装)")
    return "\n".join(lines)


def _recent_logs(limit: int = 8) -> List[Path]:
    d = config.DATA_DIR / "logs"
    if not d.is_dir():
        return []
    files = sorted([f for f in d.iterdir() if f.is_file()],
                   key=lambda f: f.stat().st_mtime, reverse=True)
    return files[:limit]


def _find_errors(limit: int = 12) -> str:
    """从日志里挑出报错行，方便一眼看到问题。"""
    keys = ("Traceback", "Error", "Exception", "失败", "出错", "错误", "⚠", "超时")
    hits: List[str] = []
    for f in _recent_logs(4):
        try:
            for ln in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                if any(k in ln for k in keys):
                    hits.append("%s | %s" % (f.name, ln.strip()[:300]))
        except Exception:
            continue
    if not hits:
        return "（最近的日志里没有明显的报错）"
    return "\n".join(hits[-limit:])


def _settings() -> Dict[str, Any]:
    from core import store

    try:
        return sanitize(store.public_settings())
    except Exception:
        return {}


def _accounts() -> List[Dict[str, Any]]:
    from core import store

    out = []
    for a in store.list_accounts():
        out.append({
            "id": a.get("id"),
            "nickname": a.get("nickname"),
            "display_name": a.get("display_name"),
            "roles": a.get("roles"),
            "status": a.get("status"),
            "need_login": a.get("need_login"),
            "login_expired_reason": a.get("login_expired_reason"),
            "has_avatar": bool(a.get("avatar")),
            "last_login_at": a.get("last_login_at"),
            "last_check_at": a.get("last_check_at"),
            "note": a.get("note"),
        })
    return out


def _jobs() -> Dict[str, Any]:
    try:
        from app import JOBS

        js = JOBS.list_jobs()[:40]
        for j in js:
            j.pop("cancel", None)
        return {"count": len(js), "jobs": sanitize(js)}
    except Exception as exc:
        return {"error": str(exc)}


async def _capture_browsers(tmp: Path) -> List[str]:
    """给每个打开着的浏览器页面截图 + 存 DOM 快照。"""
    notes: List[str] = []
    try:
        from app import BROWSERS
    except Exception as exc:
        return ["拿不到浏览器管理器：%s" % exc]

    shot_dir = tmp / "screenshots"
    dom_dir = tmp / "dom"
    shot_dir.mkdir(parents=True, exist_ok=True)
    dom_dir.mkdir(parents=True, exist_ok=True)

    try:
        open_accs = BROWSERS.open_accounts()
    except Exception:
        open_accs = []

    if not open_accs:
        notes.append("当前没有打开着的浏览器窗口（截图为空是正常的）")
        return notes

    for aid in open_accs:
        try:
            ctx = BROWSERS.context_of(aid) if hasattr(BROWSERS, "context_of") else None
            pages = []
            if ctx is not None:
                pages = [p for p in ctx.pages if not p.is_closed()]
            if not pages:
                continue
            page = pages[-1]
            safe = re.sub(r"[^A-Za-z0-9_\-]", "_", str(aid))[:40]
            try:
                await page.screenshot(path=str(shot_dir / ("%s.png" % safe)), full_page=False)
            except Exception as exc:
                notes.append("账号 %s 截图失败：%s" % (aid, exc))
            try:
                url = page.url
                title = await page.title()
                html = await page.content()
                (dom_dir / ("%s.txt" % safe)).write_text(
                    "URL: %s\nTITLE: %s\n\n%s" % (url, title, html[:400000]),
                    encoding="utf-8", errors="ignore")
                notes.append("账号 %s -> %s" % (aid, url))
            except Exception as exc:
                notes.append("账号 %s DOM 失败：%s" % (aid, exc))
        except Exception as exc:
            notes.append("账号 %s 处理出错：%s" % (aid, exc))
    return notes


def export(reason: str = "") -> Dict[str, Any]:
    """
    生成诊断包。返回 {ok, path, name, size, items}

    注意：**必须在 AsyncLoopThread 之外调用浏览器部分**，
    所以这个函数是同步的，由调用方（app.py）先用 runner 拿截图。
    """
    config.ensure_dirs()
    tmp = config.TMP_DIR / ("diag_%s" % time.strftime("%Y%m%d_%H%M%S"))
    if tmp.exists():
        shutil_rmtree(tmp)
    tmp.mkdir(parents=True, exist_ok=True)

    items: List[str] = []

    (tmp / "version.txt").write_text(_version_txt(), encoding="utf-8")
    items.append("version.txt")
    (tmp / "system.txt").write_text(_system_txt(), encoding="utf-8")
    items.append("system.txt")
    (tmp / "errors.txt").write_text(_find_errors(), encoding="utf-8")
    items.append("errors.txt")
    if reason:
        (tmp / "user_note.txt").write_text(reason, encoding="utf-8")
        items.append("user_note.txt")

    (tmp / "settings.json").write_text(
        json.dumps(_settings(), ensure_ascii=False, indent=2), encoding="utf-8")
    items.append("settings.json (已脱敏)")

    (tmp / "accounts.json").write_text(
        json.dumps(_accounts(), ensure_ascii=False, indent=2), encoding="utf-8")
    items.append("accounts.json (仅概况)")

    (tmp / "jobs.json").write_text(
        json.dumps(_jobs(), ensure_ascii=False, indent=2), encoding="utf-8")
    items.append("jobs.json")

    # 日志
    log_dir = tmp / "logs"
    log_dir.mkdir(exist_ok=True)
    for f in _recent_logs():
        try:
            size = f.stat().st_size
            data = f.read_bytes()
            if size > 2 * 1024 * 1024:            # 超过 2MB 只取最后一段
                data = data[-2 * 1024 * 1024:]
            (log_dir / f.name).write_bytes(data)
            items.append("logs/%s" % f.name)
        except Exception:
            continue

    return {"tmp": tmp, "items": items}


def shutil_rmtree(p: Path) -> None:
    import shutil

    shutil.rmtree(p, ignore_errors=True)


def make_zip(tmp: Path, items: List[str]) -> Path:
    """把临时目录打成 zip，放进 data/diag/ 方便用户找到。"""
    out_dir = config.DATA_DIR / "diag"
    out_dir.mkdir(parents=True, exist_ok=True)
    name = "诊断包_v%s_%s.zip" % (
        __import__("core.updater", fromlist=["updater"]).current_version(),
        time.strftime("%Y%m%d_%H%M%S"))
    out = out_dir / name
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(tmp.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(tmp).as_posix())
    shutil_rmtree(tmp)
    return out


def add_browser_capture(tmp: Path, notes: List[str]) -> None:
    (tmp / "browser_pages.txt").write_text(
        "当前打开的页面：\n" + "\n".join("  - " + n for n in notes), encoding="utf-8")
