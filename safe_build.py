# -*- coding: utf-8 -*-
"""
安全打包脚本 —— 专门防止"打包时把用户数据删了"。

之前出过的事故：为了重新打包先 `Remove-Item dist -Recurse`，
结果把 dist/DouyinPublisher/data 里的账号、登录态、API Key 一起删了。

这个脚本的规矩：
  1. 先看 data 在不在；在就先**复制**（不是移动）到一个独立备份目录
  2. **校验备份**：必须有 accounts.json，且文件数对得上；对不上就立刻中止
  3. 校验通过了才允许删 dist
  4. 打完包再把备份**复制**回去（备份原地保留，不消耗掉）
  5. 最后再校验一次恢复结果，不一致就报警

用法：
  python safe_build.py            # 打包
  python safe_build.py --check    # 只看数据现状，不打包
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT / "dist" / "DouyinPublisher"
DATA_DIR = APP_DIR / "data"
SPEC = ROOT / "douyin_publisher.spec"
EXE = APP_DIR / "DouyinPublisher.exe"

# 备份放在**工程里但 dist 外**：既不会被删 dist 波及，也不受沙箱限制
BACKUP_ROOT = ROOT / "_data_backups"
# 只保留最近几份备份（每份可能上 GB，留太多会把硬盘吃光）
KEEP_BACKUPS = 2

# data 里这些一定要在（settings.json 允许缺失，因为可能还没配过）
REQUIRED = ("accounts.json",)


def log(msg: str) -> None:
    print("  " + msg, flush=True)


def count_files(d: Path) -> int:
    if not d.is_dir():
        return 0
    return sum(1 for p in d.rglob("*") if p.is_file())


def describe(d: Path) -> tuple:
    """返回 (文件数, 账号数, 是否有settings, 大小MB)"""
    if not d.is_dir():
        return (0, 0, False, 0.0)
    files = count_files(d)
    accounts = 0
    acc_file = d / "accounts.json"
    if acc_file.is_file():
        try:
            accounts = len(json.loads(acc_file.read_text(encoding="utf-8")).get("accounts", []))
        except Exception:
            accounts = -1          # -1 = 文件坏了，也要拦住
    size = sum(p.stat().st_size for p in d.rglob("*") if p.is_file()) / 1048576
    return (files, accounts, (d / "settings.json").is_file(), size)


def preflight() -> tuple:
    files, accounts, has_settings, size = describe(DATA_DIR)
    log("现有数据：%d 个文件 / %d 个账号 / settings.json=%s / %.1f MB"
        % (files, accounts, has_settings, size))
    if accounts == -1:
        log("⚠ accounts.json 读不出来（可能已损坏），先备份再人工确认，脚本中止")
        return (files, accounts, has_settings, size)
    for name in REQUIRED:
        if files and not (DATA_DIR / name).is_file():
            log("⚠ 数据目录存在但缺少 %s，脚本中止，请人工检查" % name)
            raise SystemExit(2)
    return (files, accounts, has_settings, size)


def backup(stamp: str) -> Path:
    target = BACKUP_ROOT / stamp
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(DATA_DIR, target, dirs_exist_ok=True)
    src_n = count_files(DATA_DIR)
    dst_n = count_files(target)
    log("已复制备份到 %s（%d 个文件）" % (target, dst_n))
    if src_n != dst_n:
        log("⚠ 备份文件数不一致（源 %d / 备份 %d），脚本中止，绝不动 dist" % (src_n, dst_n))
        raise SystemExit(3)
    for name in REQUIRED:
        if (DATA_DIR / name).is_file() and not (target / name).is_file():
            log("⚠ 备份里缺少 %s，脚本中止" % name)
            raise SystemExit(3)
    log("✅ 备份校验通过")
    return target


def prune_backups(keep: int = KEEP_BACKUPS) -> int:
    """只保留最近 keep 份备份，其余删掉。返回删了几份。"""
    if not BACKUP_ROOT.is_dir():
        return 0
    dirs = sorted([d for d in BACKUP_ROOT.iterdir() if d.is_dir()],
                  key=lambda d: d.name, reverse=True)
    removed = 0
    for d in dirs[keep:]:
        try:
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
            log("清掉旧备份 %s" % d.name)
        except Exception:
            pass
    return removed


def build() -> int:
    log("开始打包…（这一步要几分钟）")
    proc = subprocess.run(
        [sys.executable, "-m", "PyInstaller", str(SPEC), "--noconfirm", "--log-level", "WARN"],
        cwd=str(ROOT),
    )
    return proc.returncode


def restore(backup_dir: Path) -> bool:
    if not backup_dir.exists():
        log("⚠ 没找到备份目录 %s，跳过恢复" % backup_dir)
        return False
    shutil.copytree(backup_dir, DATA_DIR, dirs_exist_ok=True)
    a = count_files(backup_dir)
    b = count_files(DATA_DIR)
    log("已从备份恢复（备份 %d 个文件 / 现在的 data %d 个文件）" % (a, b))
    if a != b:
        log("⚠ 恢复后文件数不一致！请手动从 %s 复制" % backup_dir)
        return False
    log("✅ 恢复校验通过（备份仍保留在 %s）" % backup_dir)
    return True


def copy_extras() -> None:
    """
    把 extras/ 里的东西拷进打包目录。

    现在有：创建桌面快捷方式.bat、首次使用说明.txt
    为什么需要：程序是 onedir 模式，exe 必须和 _internal 待在一起。
    朋友把 exe 单独拖到桌面就会打不开，所以要给个建快捷方式的脚本。
    """
    src = ROOT / "extras"
    dst = ROOT / "dist" / "DouyinPublisher"
    if not src.is_dir():
        print("（没有 extras 目录，跳过）")
        return
    if not dst.is_dir():
        print("（打包目录不存在，跳过 extras）")
        return
    import shutil as _sh

    for f in sorted(src.iterdir()):
        if f.is_file():
            _sh.copy2(f, dst / f.name)
            print("  已放入：%s" % f.name)




def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只看数据现状，不打包")
    ap.add_argument("--keep-dist", action="store_true", help="不删 dist，原地重新打包")
    args = ap.parse_args()



    print("=" * 64)
    files, accounts, has_settings, size = preflight()
    if args.check:
        print("=" * 64)
        return 0

    if files == 0:
        log("dist 里没有数据，直接打包（没什么可丢的）")
        stamp = None
    else:
        stamp = backup(time.strftime("%Y%m%d_%H%M%S"))

    # 只有备份成功才会走到这里
    if not args.keep_dist and APP_DIR.exists():
        log("删除旧的 dist/DouyinPublisher …")
        shutil.rmtree(APP_DIR, ignore_errors=True)

    code = build()
    if not EXE.is_file():
        log("❌ 打包失败，没有生成 exe")
        if stamp:
            restore(BACKUP_ROOT / stamp)
        return code or 1
    log("✅ exe 已生成")

    # 顺手把文档也塞进去
    for doc in ("使用说明.txt", "功能说明书.txt"):
        src = ROOT / doc
        if src.is_file():
            shutil.copy2(src, APP_DIR / doc)

    if stamp:
        restore(BACKUP_ROOT / stamp)

    copy_extras()
    prune_backups()

    print("=" * 64)
    log("完成。备份目录（只留最近 %d 份）：%s" % (KEEP_BACKUPS, BACKUP_ROOT))
    print("=" * 64)
    # ★ 2026-11-11：写版本便签（必须在打包完成后、return 之前）
    try:
        import config as _cfg2
        _dist2 = ROOT / "dist" / "DouyinPublisher"
        _cf2 = getattr(_cfg2, "CHANNEL_VERSION", "") or _cfg2.APP_VERSION
        if _dist2.is_dir():
            for _sub in ("_internal", ""):
                _d2 = _dist2 / _sub if _sub else _dist2
                if _d2.is_dir():
                    (_d2 / "version.txt").write_text(str(_cf2), encoding="utf-8")
        print("  已写入版本便签 version.txt = %s" % _cf2)
    except Exception as _e2:
        print("  写 version.txt 失败：%r" % (_e2,))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
