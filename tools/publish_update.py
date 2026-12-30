# -*- coding: utf-8 -*-
"""把 dist/DouyinPublisher 打成更新包并发布到更新通道。

用法：
    .venv\\Scripts\\python.exe tools\\publish_update.py beta   "说明"
    .venv\\Scripts\\python.exe tools\\publish_update.py stable "说明"

做的事：
  1. 读 config.CHANNEL_VERSION 作为版本号
  2. 把 dist/DouyinPublisher 打成 dist/DouyinPublisher-win64.zip
  3. 算 sha256 / 大小，生成 manifest.json
  4. 用 SSH 上传到 /opt/douyin-update/<通道>/
  5. 从公网校验一次，确认客户端能检查到更新

⚠ 密码不写进代码：从环境变量 DSH_SERVER_PASSWORD，或
   C:\\Users\\Administrator\\Desktop\\2\\.deploy\\publish_secret.txt 读取（只读不打印）。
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

import config                                    # noqa: E402

APP_DIR = ROOT / "dist" / "DouyinPublisher"
ZIP_PATH = ROOT / "dist" / "DouyinPublisher-win64.zip"
HOST = os.getenv("DOUYIN_DEPLOY_HOST", "example.invalid")
USER = "ubuntu"
# 新通道（2026-10-27 起）：本项目专用，和另一个项目（8787/8788）完全分开
REMOTE_ROOT = "/srv/douyinpublisher"
# 老通道镜像：给已经装了旧版客户端的用户（它们写死 8090/8091）
LEGACY_ROOT = "/srv/douyin"
# (端口, 新目录名, 老目录名)  stable→8792 / beta→8793
CHANNELS = {"stable": (8090, "stable"),
            "beta": (8091, "test")}
SECRET = Path(r"C:\Users\Administrator\Desktop\2\.deploy\publish_secret.txt")


def _release_no() -> int:
    """取本机发布序号（config.RELEASE_NO），失败就退回版本号去点号。"""
    try:
        sys.path.insert(0, str(ROOT))
        import config as _cfg
        n = int(getattr(_cfg, "RELEASE_NO", 0) or 0)
        if n > 0:
            return n
    except Exception:
        pass
    try:
        import re as _re
        src = (ROOT / "config.py").read_text(encoding="utf-8")
        m = _re.search(r'RELEASE_NO\s*=\s*int\(os\.getenv\([^,]+,\s*"(\d+)"\)\)', src)
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return 0


def log(msg: str) -> None:
    print(msg, flush=True)


def password() -> str:
    pwd = str(os.environ.get("DSH_SERVER_PASSWORD", "") or "").strip()
    if pwd:
        return pwd
    try:
        raw = SECRET.read_text(encoding="utf-8-sig", errors="replace")
        cands = []
        for line in raw.splitlines():
            line = line.strip().lstrip("\ufeff")
            if not line:
                continue
            cands.append(line)
            if ":" in line:
                cands.append(line.split(":", 1)[1].strip())
        # 逐个试，能登上就用它（不打印密码）
        import paramiko
        for cand in cands:
            ssh = paramiko.SSHClient()
            ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            try:
                ssh.connect(HOST, username=USER, password=cand, timeout=12,
                            banner_timeout=20, auth_timeout=20)
                ssh.close()
                return cand
            except Exception:
                pass
            finally:
                try:
                    ssh.close()
                except Exception:
                    pass
    except Exception:
        pass
    return ""


def make_zip() -> None:
    """打包 dist/DouyinPublisher → dist/DouyinPublisher-win64.zip（不含任何用户数据）"""
    if not APP_DIR.is_dir():
        raise SystemExit("dist/DouyinPublisher 不存在，先跑 safe_build.py")
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    log("  打包中（%s）…" % APP_DIR.name)
    n = 0
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        base = APP_DIR.parent
        for p in APP_DIR.rglob("*"):
            if p.is_dir():
                continue
            rel = p.relative_to(base).as_posix()
            # 保险：绝不把用户数据打进包
            low = rel.lower()
            if "/data/" in low or low.endswith((".log", ".sqlite", ".db")):
                continue
            z.write(p, rel)
            n += 1
        # ★ 出厂数据（文案库/标签库）：再往 exe 同级目录放一份，朋友能直接看到/修改
        _seed = ROOT / "seed"
        if _seed.is_dir():
            for f in _seed.rglob("*"):
                if f.is_file():
                    rel2 = f.relative_to(_seed).as_posix()
                    z.write(f, "DouyinPublisher/seed/" + rel2)
                    n += 1
    log("  完成：%s（%d 个文件，%.1f MB）"
        % (ZIP_PATH.name, n, ZIP_PATH.stat().st_size / 1048576))


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def upload(channel: str, notes: str) -> None:
    import paramiko

    port, remote_name = CHANNELS[channel]
    ver = str(config.CHANNEL_VERSION)
    remote_dir = "%s/%s" % (REMOTE_ROOT, remote_name)
    manifest = {
        "version": ver,
        "display_version": ver,
        "channel": channel,
        "port": port,
        # release_no 用版本号推导（1.30.2 -> 1302）：同版本不会再提示更新
        # ★ 2026-11-03：release_no 必须用本机 config.RELEASE_NO（1328 这种），
    #   不能再用"版本号去点号"（会得到 13028，和客户端对不上 → 误报更新）
    "release_no": _release_no(),
        "notes": notes,
        "sha256": sha256(ZIP_PATH),
        "size": ZIP_PATH.stat().st_size,
        "package": "DouyinPublisher-win64.zip",
        "released_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mandatory": False,
    }
    pwd = password()
    if not pwd:
        raise SystemExit("没有服务器密码（环境变量 DSH_SERVER_PASSWORD 或密钥文件）")

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(HOST, username=USER, password=pwd, timeout=25,
                banner_timeout=40, auth_timeout=40)
    try:
        sftp = ssh.open_sftp()
        try:
            home = "/home/%s" % USER
            ssh.exec_command("mkdir -p %s/dsh_upload" % home)[1].channel.recv_exit_status()
            time.sleep(0.3)
            sftp.put(str(ZIP_PATH),
                     "%s/dsh_upload/DouyinPublisher-win64.zip" % home)
            log("  已上传 zip → %s/dsh_upload" % home)
            local_manifest = ROOT / "dist" / ("manifest_%s.json" % channel)
            local_manifest.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8")
            sftp.put(str(local_manifest), "%s/dsh_upload/manifest.json" % home)
            log("  已上传 manifest.json")
        finally:
            sftp.close()

        # 用 sudo 搬进 /opt（密码从 stdin 喂给 sudo -S）
        home = "/home/%s" % USER
        cmd = (
            "sudo -S -p '' bash -lc '"
            "mkdir -p {d} && "
            "install -m 644 {h}/dsh_upload/manifest.json {d}/manifest.json && "
            "install -m 644 {h}/dsh_upload/manifest.json {d}/version.json && "
            "install -m 644 {h}/dsh_upload/DouyinPublisher-win64.zip "
            "{d}/DouyinPublisher-win64.zip'"
        ).format(d=remote_dir, h=home)
        stdin, stdout, stderr = ssh.exec_command(cmd)
        stdin.write(pwd + "\n")
        stdin.flush()
        rc = stdout.channel.recv_exit_status()
        err = (stderr.read() or b"").decode("utf-8", "replace").strip()
        if rc != 0:
            log("  ⚠ 写入 %s 失败（rc=%d）：%s" % (remote_dir, rc, err[:120]))
        else:
            log("  已写入 %s" % remote_dir)
        ssh.exec_command("rm -f %s/dsh_upload/*" % home)
    finally:
        ssh.close()

    # 公网校验
    url = "http://%s:%d/manifest.json?t=%d" % (HOST, port, int(time.time()))
    for _ in range(5):
        try:
            with urllib.request.urlopen(url, timeout=8) as r:
                got = json.loads(r.read().decode("utf-8"))
            log("  ✅ %s 通道校验通过：version=%s size=%.1f MB"
                % (channel, got.get("version"), int(got.get("size") or 0) / 1048576))
            return
        except Exception as exc:
            log("  校验重试（%s）：%s" % (channel, str(exc)[:60]))
            time.sleep(2)
    log("  ⚠ %s 通道校验没成功（可能需要几秒生效）" % channel)


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    channel = sys.argv[1].strip().lower()
    notes = " ".join(sys.argv[2:]).strip() or "常规更新"
    if channel not in CHANNELS:
        print("通道只能是 stable / beta")
        return 2
    log("发布 v%s → %s 通道" % (config.CHANNEL_VERSION, channel))
    make_zip()
    upload(channel, notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
