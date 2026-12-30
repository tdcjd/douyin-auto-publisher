# -*- coding: utf-8 -*-
"""一键工程体检（不启动服务器也能跑）：语法 / 结构 / 自检 / 可选 UI 冒烟。

用法：
    .venv\\Scripts\\python.exe tools\\health_check.py
    .venv\\Scripts\\python.exe tools\\health_check.py --ui     # 额外跑浏览器冒烟

设计原则：**只读检查，不改任何文件**，可以随时跑。
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OK = "✅"
BAD = "❌"
# UI 冒烟打哪个端口（默认 5000；起在别的端口时用 DOUYIN_HEALTH_PORT 覆盖）
UI_PORT = os.getenv("DOUYIN_HEALTH_PORT", "5000")


def _run(cmd, timeout=600):
    try:
        r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as exc:
        return 99, str(exc)


def check_python_syntax() -> tuple:
    files = [p for p in ROOT.rglob("*.py")
             if not any(x in str(p) for x in (".venv", "build", "dist",
                                              "_data_backups", "__pycache__"))]
    bad = []
    for f in files:
        code, out = _run([sys.executable, "-m", "py_compile", str(f)], timeout=60)
        if code != 0:
            bad.append((f.relative_to(ROOT), out.strip().splitlines()[-1:] or [""]))
    return len(files), bad


def check_js_syntax() -> tuple:
    files = [p for p in (ROOT / "static").glob("*.js")]
    bad = []
    for f in files:
        code, out = _run(["node", "--check", str(f)], timeout=60)
        if code != 0:
            bad.append((f.name, out.strip().splitlines()[-1:] or [""]))
    return len(files), bad


def check_html_structure() -> tuple:
    """index.html 的 div 配平 + 12 个 section（之前出过整页空白事故）。"""
    f = ROOT / "static" / "index.html"
    if not f.is_file():
        return False, "index.html 不存在"
    s = f.read_text(encoding="utf-8", errors="replace")
    diff = s.count("<div") - s.count("</div>")
    secs = len(re.findall(r'<section class="view[^"]*" id="\w+"', s))
    problems = []
    if diff != -1:
        problems.append("div 配平差 %d（应为 -1）" % diff)
    if secs != 12:
        problems.append("section.view 数量 %d（应为 12）" % secs)
    if 'id="viewWorkbench"' not in s:
        problems.append("缺少工作台 viewWorkbench")
    if s.count("<main") != 1 or s.count("</main>") != 1:
        problems.append("main 标签不成对")
    return (not problems), "; ".join(problems) or "div 配平 -1、12 个页面、main 配对"


def check_assets_version() -> tuple:
    """确认首页的静态资源版本是动态注入的（防止"改了前端不生效"）。"""
    code, out = _run([sys.executable, "-c",
                      "import sys; sys.path.insert(0,'.'); "
                      "import app; print(app.ASSET_VER)"], timeout=120)
    if code != 0:
        return False, "取不到 ASSET_VER：" + out.strip()[-160:]
    ver = out.strip().splitlines()[-1]
    return bool(re.fullmatch(r"[0-9a-f]{8,12}", ver or "")), "ASSET_VER=%s" % ver


def check_selftest() -> tuple:
    code, out = _run([sys.executable, "selftest.py"], timeout=1800)
    tail = [ln for ln in out.splitlines() if ("通过" in ln and "项" in ln)][-1:]
    ok = code == 0 and any("失败 0" in ln for ln in tail)
    return ok, (tail[0].strip() if tail else "没有输出汇总行")


def check_ui_smoke() -> tuple:
    """浏览器冒烟：页面能开、12 个视图在、JS 无报错、关键入口存在。"""
    try:
        # ★ Windows 沙箱下系统临时目录可能不可写，统一用项目内 data/tmp
        tmp = ROOT / "data" / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        for k in ("TMPDIR", "TMP", "TEMP"):
            os.environ[k] = str(tmp)
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return False, "没装 playwright：%r" % (exc,)
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(headless=True)
            pg = br.new_page(viewport={"width": 1400, "height": 900})
            errs = []
            pg.on("pageerror", lambda e: errs.append(str(e)[:120]))
            pg.goto("http://127.0.0.1:%s/" % UI_PORT, wait_until="domcontentloaded",
                    timeout=45000)
            pg.wait_for_timeout(4000)
            info = pg.evaluate("""() => ({
              views: document.querySelectorAll('section.view').length,
              nav: !!document.querySelector('#navAccounts'),
              chat: !!document.getElementById('chatMessages'),
              settings: !!document.getElementById('viewSettings'),
              workbench: !!document.getElementById('viewWorkbench'),
              probe: !!document.getElementById('btnDoubaoProbe'),
              health: !!document.getElementById('accHealthLine')
            })""")
            br.close()
        ok = (info["views"] == 12 and info["nav"] and info["chat"]
              and info["settings"] and info["workbench"] and not errs)
        msg = "views=%d nav=%s chat=%s settings=%s 工作台=%s 错误=%d" % (
            info["views"], info["nav"], info["chat"], info["settings"],
            info["workbench"], len(errs))
        return ok, msg
    except Exception as exc:
        return False, "冒烟失败：%s" % str(exc)[:160]


def check_spec_datas() -> tuple:
    """打包用的运行时数据文件必须写进 spec（否则打出来的包功能缺失）。"""
    spec = ROOT / "douyin_publisher.spec"
    if not spec.is_file():
        return False, "找不到 douyin_publisher.spec"
    s = spec.read_text(encoding="utf-8", errors="replace")
    need = ["doubao_guard.js", "apply_update.bat.tpl"]
    missing = [n for n in need if n not in s]
    files_ok = all((ROOT / "core" / n).is_file() for n in need)
    if missing:
        return False, "spec 里缺少：%s" % ", ".join(missing)
    if not files_ok:
        return False, "core 下缺少源文件"
    return True, "spec 已包含 doubao_guard.js 与 apply_update.bat.tpl"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ui", action="store_true", help="额外跑浏览器冒烟（需服务已在 5000）")
    args = ap.parse_args()

    print("=" * 66)
    print(" 工程体检")
    print("=" * 66)
    results = []

    n, bad = check_python_syntax()
    results.append(("Python 语法", not bad, "%d 个文件%s" % (
        n, "" if not bad else "，失败：%s" % bad[:3])))

    n, bad = check_js_syntax()
    results.append(("JS 语法", not bad, "%d 个文件%s" % (
        n, "" if not bad else "，失败：%s" % bad[:3])))

    ok, msg = check_html_structure()
    results.append(("HTML 结构", ok, msg))

    ok, msg = check_spec_datas()
    results.append(("打包数据文件", ok, msg))

    ok, msg = check_assets_version()
    results.append(("静态资源版本", ok, msg))

    ok, msg = check_selftest()
    results.append(("自检 selftest", ok, msg))

    if args.ui:
        ok, msg = check_ui_smoke()
        results.append(("界面冒烟", ok, msg))

    print()
    failed = 0
    for name, ok, msg in results:
        print("  %s %-14s %s" % (OK if ok else BAD, name, msg))
        if not ok:
            failed += 1
    print("\n  结果：%d 项通过，%d 项失败" % (len(results) - failed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
