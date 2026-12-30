# -*- coding: utf-8 -*-
"""把安装器 setup.exe 传到更新服务器（stable / beta 两个目录都放一份）。

用法：
    .venv\\Scripts\\python.exe tools\\upload_setup.py

说明：
    更新器只认 manifest.json 里的 zip，安装器是"给人手动下载"的额外文件，
    放在同一个目录里即可（8090/8091 本来就是静态目录）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import config  # noqa: E402
from publish_update import CHANNELS, HOST, REMOTE_ROOT, USER, password, log  # noqa: E402


def main() -> int:
    ver = str(getattr(config, "CHANNEL_VERSION", "") or config.APP_VERSION)
    setup = ROOT / "dist" / ("DouyinPublisher-Setup-%s.exe" % ver)
    if not setup.is_file():
        raise SystemExit("没有安装器：%s（先跑 tools/make_installer.py）" % setup)

    pwd = password()
    if not pwd:
        raise SystemExit("没有服务器密码（环境变量 DSH_SERVER_PASSWORD 或密钥文件）")

    import paramiko

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(HOST, username=USER, password=pwd, timeout=25,
                banner_timeout=40, auth_timeout=40)
    try:
        sftp = ssh.open_sftp()
        try:
            for channel, (_port, remote_name) in CHANNELS.items():
                remote_dir = "%s/%s" % (REMOTE_ROOT, remote_name)
                ssh.exec_command("mkdir -p %s" % remote_dir)[1].channel.recv_exit_status()
                remote = "%s/%s" % (remote_dir, setup.name)
                log("  上传安装器 → %s（%.1f MB）" % (remote, setup.stat().st_size / 1024 / 1024))
                sftp.put(str(setup), remote)
                ssh.exec_command("chmod 644 %s" % remote)[1].channel.recv_exit_status()
        finally:
            sftp.close()
    finally:
        ssh.close()

    for channel, (port, _n) in CHANNELS.items():
        log("  下载地址：http://%s:%d/%s" % (HOST, port, setup.name))
    log("✅ 安装器已上传（stable + beta）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
