# -*- coding: utf-8 -*-
"""小千川投放助手 —— 入口。

用法（开发）：
    .venv\\Scripts\\python.exe mini_qc\\run.py           打开界面（默认 127.0.0.1:5099）
    .venv\\Scripts\\python.exe mini_qc\\run.py --port 5099 --no-window
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

MINI = Path(__file__).resolve().parent
if str(MINI.parent) not in sys.path:
    sys.path.insert(0, str(MINI.parent))

from mini_qc import bootstrap   # noqa: E402

bootstrap.init()

from mini_qc.app import create_app   # noqa: E402
from mini_qc import worker           # noqa: E402


def _open_browser(url: str) -> None:
    """用 Chrome 的 app 模式打开（没装就用默认浏览器）。"""
    time.sleep(1.2)
    chrome = None
    for p in (os.path.join(os.environ.get("ProgramFiles", ""),
                           "Google", "Chrome", "Application", "chrome.exe"),
              os.path.join(os.environ.get("ProgramFiles(x86)", ""),
                           "Google", "Chrome", "Application", "chrome.exe"),
              os.path.join(os.environ.get("LOCALAPPDATA", ""),
                           "Google", "Chrome", "Application", "chrome.exe")):
        if p and Path(p).is_file():
            chrome = p
            break
    try:
        if chrome:
            import subprocess
            subprocess.Popen([chrome, "--app=%s" % url,
                              "--start-maximized", "--no-first-run"],
                             close_fds=True)
            return
    except Exception:
        pass
    try:
        webbrowser.open(url)
    except Exception:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int,
                    default=int(os.getenv("QCMINI_PORT", "5099")))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-window", action="store_true", help="不开浏览器窗口")
    args = ap.parse_args()

    app = create_app()
    url = "http://%s:%d/" % (args.host, args.port)
    print("%s v%s" % (bootstrap.APP_NAME, bootstrap.VERSION))
    print("数据目录：%s" % bootstrap.MINI_DATA)
    print("打开：%s" % url)
    if not args.no_window:
        threading.Thread(target=_open_browser, args=(url,), daemon=True).start()
    try:
        app.run(host=args.host, port=args.port, threaded=True,
                debug=False, use_reloader=False)
    finally:
        try:
            worker.stop_all()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
