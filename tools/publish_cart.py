# -*- coding: utf-8 -*-
"""发布「选品车助手」（QCCart）到更新通道：
   http://example.invalid:8090/qccart       （stable）
   http://example.invalid:8091/qccart-test  （test）
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

HOST, USER = os.getenv("DOUYIN_DEPLOY_HOST", "example.invalid"), "ubuntu"
STABLE_DIR = "/srv/douyinpublisher/stable/qccart"
TEST_DIR = "/srv/douyinpublisher/test/qccart-test"
STABLE_URL = "http://%s:8090/qccart" % HOST
TEST_URL = "http://%s:8091/qccart-test" % HOST

APP_DIR = ROOT / "dist" / "QCCart"
ZIP = ROOT / "dist" / "QCCart-win64.zip"
SECRET = Path(r"C:\Users\Administrator\Desktop\2\.deploy\publish_secret.txt")


def version() -> str:
    try:
        from mini_cart import bootstrap

        return bootstrap.VERSION
    except Exception:
        return "1.0.0"


def password() -> str:
    p = str(os.environ.get("DSH_SERVER_PASSWORD", "") or "").strip()
    if p:
        return p
    cands = []
    try:
        for line in SECRET.read_text(encoding="utf-8-sig",
                                     errors="replace").splitlines():
            line = line.strip().lstrip("\ufeff")
            if line:
                cands.append(line)
                if ":" in line:
                    cands.append(line.split(":", 1)[1].strip())
    except Exception:
        pass
    import paramiko

    for c in cands:
        s = paramiko.SSHClient()
        s.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            s.connect(HOST, username=USER, password=c, timeout=12,
                      banner_timeout=20, auth_timeout=20)
            s.close()
            return c
        except Exception:
            pass
        finally:
            try:
                s.close()
            except Exception:
                pass
    return ""


def make_zip() -> None:
    if not (APP_DIR / "QCCart.exe").is_file():
        raise SystemExit("dist/QCCart/QCCart.exe 不存在，先跑 PyInstaller")
    if ZIP.exists():
        ZIP.unlink()
    n = 0
    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in APP_DIR.rglob("*"):
            if p.is_dir():
                continue
            if "\\data\\" in str(p):
                continue          # 别把本地账号数据打进去
            z.write(p, p.relative_to(APP_DIR.parent).as_posix())
            n += 1
        # 说明、启动/结束脚本
        for extra in (ROOT / "mini_cart" / "使用说明.txt",
                      ROOT / "mini_cart" / "启动.bat",
                      ROOT / "mini_cart" / "结束选品车.bat"):
            if extra.is_file():
                z.write(extra, "QCCart/" + extra.name)
                n += 1
        # ★ 自带的文案库 / 标签库（朋友开箱即用）
        seed = ROOT / "mini_cart" / "seed"
        if seed.is_dir():
            for f in seed.rglob("*"):
                if f.is_file():
                    z.write(f, "QCCart/seed/" + f.name)
                    n += 1
    print("  已打包：%s（%d 个文件，%.1f MB）"
          % (ZIP.name, n, ZIP.stat().st_size / 1048576))


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for c in iter(lambda: fh.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def publish(target_dir: str, url: str, notes: str, pwd: str) -> None:
    import paramiko

    ver = version()
    manifest = {
        "version": ver,
        "display_version": ver,
        "release_no": 100,
        "notes": notes,
        "sha256": sha256(ZIP),
        "size": ZIP.stat().st_size,
        "package": ZIP.name,
        "released_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mandatory": False,
    }
    mf = ROOT / "dist" / "qccart_manifest.json"
    mf.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                  encoding="utf-8")

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(HOST, username=USER, password=pwd, timeout=25,
                banner_timeout=40, auth_timeout=40)
    home = "/home/%s" % USER
    try:
        sftp = ssh.open_sftp()
        try:
            ssh.exec_command("mkdir -p %s/qc_upload" % home)
            time.sleep(0.3)
            sftp.put(str(ZIP), "%s/qc_upload/%s" % (home, ZIP.name))
            sftp.put(str(mf), "%s/qc_upload/manifest.json" % home)
        finally:
            sftp.close()
        cmd = ("sudo -S -p '' bash -lc 'mkdir -p {d} && "
               "install -m 644 {h}/qc_upload/{z} {d}/{z} && "
               "install -m 644 {h}/qc_upload/manifest.json {d}/manifest.json && "
               "rm -f {h}/qc_upload/*'").format(d=target_dir, h=home, z=ZIP.name)
        stdin, out, err = ssh.exec_command(cmd)
        stdin.write(pwd + "\n")
        stdin.flush()
        rc = out.channel.recv_exit_status()
        e = (err.read() or b"").decode("utf-8", "replace").strip()
        print("  写入 %s -> %s %s" % (target_dir, "OK" if rc == 0 else "失败",
                                     e[:100] if rc else ""))
    finally:
        ssh.close()

    for _ in range(5):
        try:
            with urllib.request.urlopen(url + "/manifest.json?t=%d" % int(time.time()),
                                       timeout=10) as r:
                d = json.loads(r.read().decode("utf-8"))
            print("  ✅ %s 校验：version=%s size=%.1f MB"
                  % (url, d.get("version"), int(d.get("size") or 0) / 1048576))
            return
        except Exception as exc:
            print("  校验重试：%s" % str(exc)[:60])
            time.sleep(2)


def main() -> int:
    notes = " ".join(sys.argv[1:]).strip() or "选品车助手 首次发布"
    pwd = password()
    if not pwd:
        print("没有服务器密码")
        return 1
    make_zip()
    publish(STABLE_DIR, STABLE_URL, notes, pwd)
    publish(TEST_DIR, TEST_URL, notes, pwd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
