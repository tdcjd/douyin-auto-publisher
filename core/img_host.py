# -*- coding: utf-8 -*-
"""把**本地图片**转成**公网地址**（传到我们自己的更新服务器，用它的 8090 端口访问）。

用途：Agnes / 百炼这类供应商只接受公网图片 URL，一键成片截的是本地图，
以前直接报「要求图片是公网可访问的地址」→ 现在自动上传换 URL。
"""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path
from typing import Optional

HOST = os.getenv("DOUYIN_DEPLOY_HOST", "example.invalid")
USER = "ubuntu"
PUB_DIR = "/srv/douyin/stable/pub"          # 8090 端口能直接访问
BASE_URL = "http://%s:8090/pub" % HOST
CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "tmp" / "imgurl"
SECRET_CANDIDATES = (
    Path(r"C:\Users\Administrator\Desktop\2\.deploy\publish_secret.txt"),
    Path(__file__).resolve().parent.parent / ".deploy" / "publish_secret.txt",
)


def _password() -> str:
    pwd = str(os.environ.get("DSH_SERVER_PASSWORD", "") or "").strip()
    if pwd:
        return pwd
    for f in SECRET_CANDIDATES:
        try:
            if not f.is_file():
                continue
            for line in f.read_text(encoding="utf-8-sig",
                                    errors="replace").splitlines():
                line = line.strip().lstrip("\ufeff")
                if line:
                    return line
        except Exception:
            continue
    return ""


def _cache_path(src: Path) -> Path:
    h = hashlib.sha1(("v3|" + str(src) + "|" + str(src.stat().st_mtime)).encode("utf-8")).hexdigest()[:16]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR / ("%s.url" % h)


def publicize(path: str, log=None) -> Optional[str]:
    """
    把本地图片传到公网，返回可访问 URL；失败返回 None（调用方自己决定怎么报错）。
    已经 http(s) 的直接原样返回。
    """
    src = str(path or "").strip()
    if not src:
        return None
    if src.startswith(("http://", "https://")):
        return src
    p = Path(src)
    if not p.is_file():
        return None
    cp = _cache_path(p)
    try:
        if cp.is_file():
            url = cp.read_text(encoding="utf-8").strip()
            if url:
                return url
    except Exception:
        pass

    pwd = _password()
    if not pwd:
        if log:
            log("  ⚠ 没有服务器密码，无法把本地图转成公网地址")
        return None
    # ★ 供应商对格式敏感（webp 常被拒），统一转成 jpg 再传
    suffix = (p.suffix or ".jpg").lower()
    src_to_send = p
    if suffix not in (".jpg", ".jpeg", ".png"):
        try:
            from PIL import Image

            _jpg = CACHE_DIR / (p.stem + ".jpg")
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            im = Image.open(p).convert("RGB")
            im.save(_jpg, "JPEG", quality=92)
            src_to_send = _jpg
            suffix = ".jpg"
            if log:
                log("  图片 %s → 已转 jpg" % suffix)
        except Exception:
            pass
    name = "img_%s_%s%s" % (time.strftime("%Y%m%d_%H%M%S"),
                            hashlib.md5(src_to_send.read_bytes()).hexdigest()[:8],
                            suffix)
    remote = "%s/%s" % (PUB_DIR, name)
    home = "/home/%s" % USER
    try:
        import paramiko

        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(HOST, username=USER, password=pwd, timeout=20,
                    banner_timeout=30, auth_timeout=30)
        try:
            sftp = ssh.open_sftp()
            try:
                tmp = "%s/%s" % (home, name)
                sftp.put(str(src_to_send), tmp)
                cmd = ("sudo -S -p '' bash -lc 'mkdir -p {d} && "
                       "install -m 644 {t} {d}/{n} && rm -f {t}'"
                       ).format(d=PUB_DIR, t=tmp, n=name)
                stdin, stdout, stderr = ssh.exec_command(cmd)
                stdin.write(pwd + "\n")
                stdin.flush()
                rc = stdout.channel.recv_exit_status()
                if rc != 0:
                    err = (stderr.read() or b"").decode("utf-8", "replace")
                    if log:
                        log("  ⚠ 传到服务器失败：%s" % err.strip()[:80])
                    return None
            finally:
                sftp.close()
        finally:
            ssh.close()
        url = "%s/%s" % (BASE_URL, name)
        try:
            cp.write_text(url, encoding="utf-8")
        except Exception:
            pass
        if log:
            log("  本地图已转公网地址：%s" % url)
        return url
    except Exception as exc:
        if log:
            log("  ⚠ 转公网地址出错：%s" % str(exc)[:80])
        return None
