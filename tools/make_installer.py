# -*- coding: utf-8 -*-
"""把 dist/DouyinPublisher 打成单文件安装器 setup.exe（C# 编译，不依赖 Inno/7z）。

用法：
    .venv\\Scripts\\python.exe tools\\make_installer.py            # 用 dist 里现有包
    .venv\\Scripts\\python.exe tools\\make_installer.py --keep-zip # 保留中间 payload.zip

产物：
    dist\\DouyinPublisher-Setup-<版本>.exe

原理：
    ① 把 dist\\DouyinPublisher 压成 payload.zip（排除 data / 更新残留 / 日志）
    ② 版本号写成 version.txt
    ③ 用系统自带 csc.exe 编译 installer\\Installer.cs，
       把 payload.zip 和 version.txt 作为资源嵌进去
    ④ 安装器默认装到 %LOCALAPPDATA%\\DouyinPublisher，保留已有 data
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
APP_DIR = DIST / "DouyinPublisher"
CS = ROOT / "installer" / "Installer.cs"
CSC_CANDIDATES = [
    Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
    Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
]
EXCLUDE_DIRS = {"data", "_update_stage", "__pycache__"}
EXCLUDE_NAMES = {"_apply_update_v2.bat"}


def read_version() -> str:
    for rel in ("_internal/version.txt", "version.txt"):
        f = APP_DIR / rel
        if f.is_file():
            return f.read_text(encoding="utf-8", errors="replace").strip()
    return "0.0.0"


def make_payload(out_zip: Path) -> tuple:
    n = 0
    skipped = 0
    t0 = time.time()
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in APP_DIR.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(APP_DIR)
            parts = [p.lower() for p in rel.parts]
            if parts and parts[0] in EXCLUDE_DIRS:
                skipped += 1
                continue
            if any(p in EXCLUDE_DIRS for p in parts):
                skipped += 1
                continue
            if rel.name in EXCLUDE_NAMES or rel.suffix.lower() == ".log":
                skipped += 1
                continue
            z.write(str(f), str(rel).replace("\\", "/"))
            n += 1
    return n, skipped, time.time() - t0


def compile_installer(payload: Path, ver_txt: Path, out_exe: Path) -> None:
    """编译安装器：**先编到 build\\installer 再挪到 dist**。

    为什么不在 dist 里直接编译：csc 写 dist 目录时偶发 CS0016（拒绝访问），
    编到 build 目录再 move 一直稳定。
    """
    csc = next((p for p in CSC_CANDIDATES if p.is_file()), None)
    if csc is None:
        raise SystemExit("找不到 csc.exe（需要 .NET Framework 4.x）")
    stage = ROOT / "build" / "installer"
    stage.mkdir(parents=True, exist_ok=True)
    staged_exe = stage / out_exe.name
    if staged_exe.exists():
        try:
            staged_exe.unlink()
        except Exception:
            pass
    cmd = [
        str(csc),
        "/nologo", "/target:winexe", "/optimize+", "/codepage:65001",
        "/out:" + str(staged_exe),
        "/r:System.Windows.Forms.dll",
        "/r:System.Drawing.dll",
        "/r:System.IO.Compression.dll",
        "/r:System.IO.Compression.FileSystem.dll",
        "/resource:" + str(payload) + ",payload.zip",
        "/resource:" + str(ver_txt) + ",version.txt",
        str(CS),
    ]
    # ★ 关键：csc 会往 %TEMP% 写中间文件；这台机器/沙箱下 TEMP 可能不可写
    #   （表现就是 CS0016 “拒绝访问”），所以给编译进程指定项目内的临时目录。
    env = dict(os.environ)
    ctmp = stage / "ctmp"
    ctmp.mkdir(parents=True, exist_ok=True)
    for k in ("TMPDIR", "TMP", "TEMP"):
        env[k] = str(ctmp)
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env)
    if r.returncode != 0:
        print(r.stdout[-3000:])
        print(r.stderr[-3000:])
        raise SystemExit("编译安装器失败（csc 返回 %d）" % r.returncode)
    warn = [ln for ln in (r.stdout or "").splitlines() if "warning" in ln.lower()]
    if warn:
        print("  csc 警告 %d 条（可忽略）：" % len(warn))
        for ln in warn[:3]:
            print("   ", ln.strip()[:120])
    try:
        if out_exe.exists():
            out_exe.unlink()
    except Exception:
        pass
    shutil.move(str(staged_exe), str(out_exe))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep-zip", action="store_true")
    args = ap.parse_args()

    if not APP_DIR.is_dir():
        raise SystemExit("没有 dist\\DouyinPublisher，请先打包（safe_build.py）")
    if not CS.is_file():
        raise SystemExit("缺少 installer\\Installer.cs")

    ver = read_version()
    print("=" * 60)
    print(" 制作安装器  v%s" % ver)
    print("=" * 60)

    # 注意：不要用 tempfile.mkdtemp() —— 它会给 8.3 短路径（%TEMP%\DP_SET~1），
    # csc 读/写带大资源时会出现 CS0016/CS1566（拒绝访问/找不到文件）。
    tmp = ROOT / "build" / "installer"
    if tmp.exists():
        if not args.keep_zip:
            shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    payload = tmp / "payload.zip"
    ver_txt = tmp / "version.txt"
    ver_txt.write_text(ver + "\n", encoding="utf-8")
    out_exe = DIST / ("DouyinPublisher-Setup-%s.exe" % ver)

    try:
        print("  ① 打包 payload.zip …")
        n, skipped, dt = make_payload(payload)
        mb = payload.stat().st_size / 1024 / 1024
        print("     %d 个文件，%.1f MB（跳过 %d 个 data/残留/日志），用时 %.1fs"
              % (n, mb, skipped, dt))

        print("  ② 编译安装器 exe …")
        t0 = time.time()
        compile_installer(payload, ver_txt, out_exe)
        print("     完成，用时 %.1fs" % (time.time() - t0))
    finally:
        if args.keep_zip:
            keep = DIST / "payload.zip"
            try:
                shutil.copy2(str(payload), str(keep))
                print("  （payload.zip 已保留：%s）" % keep)
            except Exception:
                pass
        if not args.keep_zip:
            shutil.rmtree(tmp, ignore_errors=True)

    size = out_exe.stat().st_size / 1024 / 1024
    print("\n  ✅ 安装器：%s" % out_exe)
    print("     大小：%.1f MB（对比 zip %.1f MB）"
          % (size, (DIST / "DouyinPublisher-win64.zip").stat().st_size / 1024 / 1024
             if (DIST / "DouyinPublisher-win64.zip").is_file() else 0))
    print("     静默安装：Setup.exe --silent --dir=\"D:\\DouyinPublisher\" --desktop=0 --launch=0")
    print("     静默卸载：unins.exe --uninstall --silent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
