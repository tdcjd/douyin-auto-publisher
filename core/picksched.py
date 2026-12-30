# -*- coding: utf-8 -*-
"""
选品定时抓取。

用户要求："每天早上可以根据我规定的时间自动抓取商品，**即使不打开项目软件**"。

做到这一点只能靠 Windows 计划任务（schtasks）：
  注册一个每天固定时间跑 `DouyinPublisher.exe --scrape-picks` 的任务；
  那个模式不开界面，抓完写进 data/picks/ 就退出。
  下次打开软件，界面直接读最新结果。

任务名固定，重复注册就是覆盖，不会越积越多。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional

TASK_NAME = "DouyinPublisher_Picks"


def _exe_path() -> str:
    """
    要注册进计划任务的程序路径。

    * 打包后：就是 DouyinPublisher.exe 自己
    * 源码运行：用 pythonw.exe + desktop.py（不弹黑框）
    """
    if getattr(sys, "frozen", False):
        return sys.executable
    root = Path(__file__).resolve().parent.parent
    pyw = root / ".venv" / "Scripts" / "pythonw.exe"
    if not pyw.is_file():
        pyw = Path(sys.executable)
        if pyw.name.lower() == "python.exe":
            cand = pyw.with_name("pythonw.exe")
            if cand.is_file():
                pyw = cand
    return "%s|%s" % (pyw, root / "desktop.py")


def _task_command(exe: str) -> str:
    """拼出计划任务要执行的命令行。"""
    if "|" in exe:
        pyw, script = exe.split("|", 1)
        return '"%s" "%s" --scrape-picks' % (pyw, script)
    return '"%s" --scrape-picks' % exe


def available() -> bool:
    return os.name == "nt"


def status() -> Dict[str, Any]:
    """查这个计划任务现在是什么状态。"""
    if not available():
        return {"supported": False, "installed": False, "detail": "只有 Windows 支持"}
    try:
        out = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "LIST"],
                             capture_output=True, text=True, timeout=25)
    except Exception as exc:
        return {"supported": True, "installed": False, "detail": str(exc)}
    if out.returncode != 0:
        return {"supported": True, "installed": False, "detail": "还没注册"}
    text = out.stdout or ""
    when = ""
    for line in text.splitlines():
        if ":" in line and ("开始时间" in line or "Start Time" in line
                            or "下次运行时间" in line or "Next Run Time" in line):
            when = line.split(":", 1)[1].strip()
            break
    return {"supported": True, "installed": True, "detail": "已注册",
            "next_run": when, "raw": text[:600]}


def install(time_str: str, prompt: str = "") -> Dict[str, Any]:
    """
    注册（或更新）每天定时抓取。

    time_str 形如 "08:30"。返回 {"ok":bool, "message":str}
    """
    if not available():
        return {"ok": False, "message": "只有 Windows 支持定时抓取"}
    t = (time_str or "").strip()
    if not t or ":" not in t:
        return {"ok": False, "message": "时间格式不对，应该是 08:30 这样"}

    exe = _exe_path()
    cmd = _task_command(exe)
    try:
        out = subprocess.run(
            ["schtasks", "/Create", "/TN", TASK_NAME, "/TR", cmd,
             "/SC", "DAILY", "/ST", t, "/F"],
            capture_output=True, text=True, timeout=40)
    except Exception as exc:
        return {"ok": False, "message": "注册计划任务失败：%s" % exc}

    if out.returncode != 0:
        msg = (out.stderr or out.stdout or "").strip()
        return {"ok": False, "message": "注册计划任务失败：%s" % msg[:200]}

    # 顺手让它"错过的也补跑"（电脑当时没开机的话，开机后补一次）
    try:
        subprocess.run(["schtasks", "/Change", "/TN", TASK_NAME,
                        "/RI", "0", "/IT"], capture_output=True, timeout=25)
    except Exception:
        pass

    extra = ""
    if prompt:
        extra = "，抓取品类「%s」" % prompt
    return {"ok": True,
            "message": "已开启每天 %s 自动抓取%s。"
                       "**即使不打开本软件，到点也会自动抓**（用 Windows 计划任务），"
                       "下次打开软件直接看最新结果。" % (t, extra)}


def remove() -> Dict[str, Any]:
    """关掉定时抓取。"""
    if not available():
        return {"ok": False, "message": "只有 Windows 支持"}
    try:
        out = subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
                             capture_output=True, text=True, timeout=25)
    except Exception as exc:
        return {"ok": False, "message": str(exc)}
    if out.returncode != 0:
        return {"ok": True, "message": "本来就没开定时抓取"}
    return {"ok": True, "message": "已关闭定时抓取"}


def sync_to_settings() -> Dict[str, Any]:
    """让计划任务和界面里的设置保持一致（保存设置后调一次）。"""
    from core import picks

    sc = picks.schedule()
    if not sc.get("enabled"):
        r = remove()
        return {"ok": r.get("ok", True), "message": "定时抓取已关闭"}
    if not (sc.get("prompt") or "").strip():
        return {"ok": False, "message": "开了定时抓取，但没填要抓的品类"}
    return install(sc.get("time") or "08:30", sc.get("prompt") or "")


# --------------------------------------------------------------------------
# 无界面模式：计划任务跑的就是这个
# --------------------------------------------------------------------------
def run_headless() -> int:
    """
    `DouyinPublisher.exe --scrape-picks` 走这里。

    不开界面、不注册 Flask 路由，抓完就退出。
    日志写到 data/logs/picks_headless.log，出问题可以查。
    """
    import time

    import config
    from core import picks

    config.ensure_dirs()
    picks.ensure_dirs()
    log_dir = config.DATA_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "picks_headless.log"

    def _w(msg: str) -> None:
        line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
        try:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass

    sc = picks.schedule()
    prompt = (sc.get("prompt") or "").strip()
    if not prompt:
        _w("没设置要抓的品类，退出")
        return 1
    _w("开始定时抓取：品类=%s，数量=%s" % (prompt, sc.get("top")))

    try:
        from core.browser import BrowserManager
        from core.jobs import JobManager
        from core.runner import AsyncLoopThread

        runner = AsyncLoopThread()
        browsers = BrowserManager()
        jobs = JobManager(runner, browsers)
        res = jobs.start_picks(
            {"prompt": prompt, "account_id": sc.get("account_id") or "",
             "top": sc.get("top") or 20},
            source="auto")
        jid = res.get("id") or ""
        _w("任务已提交：%s，等它跑完…" % jid)

        # 等任务结束（最多 15 分钟）
        deadline = time.time() + 15 * 60
        while time.time() < deadline:
            job = jobs._jobs.get(jid)
            if job is None:
                break
            if job.status in ("success", "failed", "stopped"):
                _w("结束：%s / %s" % (job.status, job.message))
                for rec in list(job.logs)[-20:]:
                    _w("   " + (rec.get("msg") if isinstance(rec, dict) else str(rec)))
                try:
                    runner.run(browsers.shutdown(), timeout=25.0)
                except Exception:
                    pass
                return 0 if job.status == "success" else 1
            time.sleep(2.0)
        _w("等超时了，放弃")
        try:
            jobs.force_stop_all()
            runner.run(browsers.shutdown(), timeout=25.0)
        except Exception:
            pass
        return 1
    except Exception as exc:
        import traceback

        _w("出错：%s" % exc)
        _w(traceback.format_exc()[-1500:])
        return 1
