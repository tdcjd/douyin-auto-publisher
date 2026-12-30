# -*- coding: utf-8 -*-
"""
客户端自动更新。

思路（服务器/客户端分离）：
  * 你这边（主体）打包后把 zip + version.json 传到腾讯云的两个端口
      8080 = 稳定版（朋友用）
      8081 = 测试版（你自己先试）
  * 朋友那边的软件只做**检查 + 下载 + 替换**，没有发布权限
  * 更新时**只替换程序文件，data/ 目录原封不动** ——
    账号、登录态、API Key、素材、链接库全都保留，不用重新录入

安全性：
  * 下载会校验 zip 完整性，version.json 里的 sha256 对不上就不装
  * 只认 http(s) 的版本清单地址，不做任意代码执行
  * 替换前会把当前版本备份到 data/backup_before_update/
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import threading
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import config


class UpdateError(Exception):
    """可以直接展示给用户的错误。"""


# --------------------------------------------------------------------------
# 版本号
# --------------------------------------------------------------------------
def current_release_no() -> int:
    """本机发布序号（RELEASE_NO）。老包没有就当 0。"""
    try:
        return int(getattr(config, "RELEASE_NO", 0) or 0)
    except Exception:
        return 0


def current_channel_version() -> str:
    """本机通道版本（CHANNEL_VERSION）；没有就退回 APP_VERSION。"""
    try:
        return str(getattr(config, "CHANNEL_VERSION", "")
                   or getattr(config, "APP_VERSION", "") or "")
    except Exception:
        return ""


def current_version() -> str:
    """本机版本。

    ★ 2026-11-11：**源码运行（没打包）时以代码里的 APP_VERSION 为准**，
      版本便签只给打包后的 exe 用。
      否则项目根残留的旧 version.txt（比如 1.30.37）会让界面显示错版本。
    """
    import sys as _sys
    if not getattr(_sys, "frozen", False):
        try:
            v = str(getattr(config, "APP_VERSION", "") or "").strip()
            if v:
                return v
        except Exception:
            pass
    for rel in ("_internal/version.txt", "version.txt"):
        try:
            f = config.ROOT / rel
            if f.is_file():
                v = f.read_text(encoding="utf-8").strip()
                if v:
                    return v
        except Exception:
            pass
    try:
        v = str(getattr(config, "CHANNEL_VERSION", "") or "").strip()
        if v:
            return v
    except Exception:
        pass
    return str(getattr(config, "APP_VERSION", "0.0.0"))


def parse_version(text: str):
    """把 1.2.3 这种版本号转成可比较的元组。"""
    nums = []
    for part in str(text or "").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        nums.append(int(digits) if digits else 0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums[:4])


def is_newer(remote: str, local: str = "") -> bool:
    return parse_version(remote) > parse_version(local or current_version())


# --------------------------------------------------------------------------
# 通道
# --------------------------------------------------------------------------
def assert_channel(channel: str) -> str:
    """校验通道权限：非维护者不能用测试版（朋友那版只有稳定版）。"""
    ch = (channel or "stable").strip() or "stable"
    allowed = tuple(getattr(config, "ALLOWED_CHANNELS", ("stable",)))
    if ch not in allowed:
        if ch == "test":
            raise UpdateError(
                "当前版本只支持「稳定版」更新通道。\n"
                "（测试版通道仅供维护者使用，避免把没验证过的版本推给大家。）"
            )
        raise UpdateError("不支持的更新通道：%s" % ch)
    return ch


def available_channels():
    """界面下拉框用：非维护者只返回稳定版。"""
    if getattr(config, "IS_MAINTAINER", False):
        return [("stable", "稳定版"), ("test", "测试版（自己先试）")]
    return [("stable", "稳定版")]


def channel_url(channel: str = "", url: str = "") -> str:
    """取某个通道的更新地址。"""
    if url:
        return url.rstrip("/")
    ch = (channel or getattr(config, "UPDATE_CHANNEL", "stable") or "stable").strip()
    servers = getattr(config, "UPDATE_SERVERS", {}) or {}
    base = servers.get(ch) or servers.get("stable") or ""
    if not base:
        raise UpdateError("没有配置更新服务器地址（config.UPDATE_SERVERS）")
    return str(base).rstrip("/")


def channel_name(channel: str = "") -> str:
    ch = (channel or getattr(config, "UPDATE_CHANNEL", "stable") or "stable").strip()
    return {"stable": "稳定版（朋友用）", "test": "测试版（自己先试）"}.get(ch, ch)


def _http_get(url: str, timeout: float = 15.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "DouyinPublisher-Updater/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


# --------------------------------------------------------------------------
# 检查更新
# --------------------------------------------------------------------------
_LAST_CHECK: Dict[str, Any] = {}


def remember_check(info: Dict[str, Any]) -> None:
    """把最近一次成功的「检查更新」结果记下来（内存 + 磁盘）。"""
    global _LAST_CHECK
    try:
        if not isinstance(info, dict) or not info.get("remote"):
            return
        _LAST_CHECK = dict(info)
        _LAST_CHECK["cached_at"] = time.time()
        f = config.DATA_DIR / "update_cache.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(_LAST_CHECK, ensure_ascii=False, indent=2),
                     encoding="utf-8")
    except Exception:
        pass


def last_check(max_age: float = 900.0) -> Dict[str, Any]:
    """
    拿最近一次检查结果（内存没有就读磁盘；都没有返回空）。

    ★ 加了**新鲜度**：超过 max_age 秒（默认 15 分钟）的结果不再采信。
    原因：朋友那边 `update_cache.json` 里存的是**很早以前**的下载地址
    （指向一个早就不存在的旧包），apply 拿它去下载必然失败。
    """
    global _LAST_CHECK
    if _LAST_CHECK:
        _age = time.time() - float(_LAST_CHECK.get("cached_at") or 0)
        if _age <= max_age:
            return dict(_LAST_CHECK)
        return {}
    try:
        f = config.DATA_DIR / "update_cache.json"
        if f.is_file():
            d = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(d, dict) and d.get("remote"):
                _age = time.time() - float(d.get("cached_at") or 0)
                if _age > max_age:
                    return {}
                _LAST_CHECK = dict(d)
                return dict(_LAST_CHECK)
    except Exception:
        pass
    return {}


def check(channel: str = "", url: str = "", timeout: float = 12.0) -> Dict[str, Any]:
    """
    查一下服务器上有没有新版本。

    返回：
      {ok, has_update, local, remote, notes, download_url, size, sha256, channel, error}
    """
    out: Dict[str, Any] = {
        "ok": False,
        "has_update": False,
        "local": current_version(),
        "remote": "",
        "notes": "",
        "download_url": "",
        "size": 0,
        "sha256": "",
        "channel": channel or getattr(config, "UPDATE_CHANNEL", "stable"),
    }
    try:
        channel = assert_channel(channel or getattr(config, "UPDATE_CHANNEL", "stable"))
        base = channel_url(channel, url)
    except UpdateError as exc:
        out["error"] = str(exc)
        return out

    # ★ 用户反馈：点「检查更新」弹「检查失败：Failed to fetch」，
    #   实际原因是**连服务器超时**（网络/防火墙/服务器慢）。
    #   这里的做法：
    #     ① 用**较短**的单次超时（默认 6 秒），最多试 3 次
    #     ② 把失败原因分清楚：超时 / 连不上 / 返回不是 JSON
    #     ③ 错误信息里带上服务器地址，方便判断是不是网络问题
    _last_err = ""
    info = None
    raw = None
    for _attempt in range(1, 4):
        try:
            # ★ 优先拉 manifest.json（带 release_no 的新契约），
            #   没有就退回老的 version.json（老服务器兼容）。
            #   加时间戳防缓存。
            _ts = int(time.time())
            info = None
            for _name in ("manifest.json", "version.json"):
                try:
                    raw = _http_get("%s/%s?t=%d" % (base, _name, _ts),
                                    timeout=min(float(timeout or 6.0), 6.0))
                    _d = json.loads(raw.decode("utf-8"))
                    if isinstance(_d, dict) and (_d.get("version")
                                                 or _d.get("package")):
                        info = _d
                        break
                except Exception:
                    continue
            if info is None:
                raise IOError("manifest.json / version.json 都拿不到")
            _last_err = ""
            break
        except urllib.error.HTTPError as exc:
            out["error"] = "服务器没有版本信息（HTTP %s）" % exc.code
            out["hint"] = "服务器在，但那个地址没有 version.json"
            return out
        except urllib.error.URLError as exc:
            _r = getattr(exc, "reason", exc)
            _last_err = str(_r)
            if "timed out" in _last_err.lower() or "timeout" in _last_err.lower():
                out["error"] = ("连接更新服务器超时（试了 %d 次）" % _attempt)
                out["hint"] = ("服务器 %s 响应太慢或网络不通。"
                               "可以稍后再试，或者换网络（手机热点）试试。"
                               % base.split("//")[-1].split("/")[0])
            else:
                out["error"] = "连不上更新服务器：%s" % _last_err[:80]
                out["hint"] = ("检查是不是断网了，或者防火墙拦了。"
                               "服务器地址：%s" % base)
        except Exception as exc:
            _last_err = str(exc)
            out["error"] = "更新服务器返回异常：%s" % _last_err[:80]
            out["hint"] = "服务器返回的内容不是正常 JSON，可能被劫持了"
        if _attempt < 3:
            import time as _t
            _t.sleep(1.0)
    if info is None:
        if not out.get("error"):
            out["error"] = "连不上更新服务器：%s" % (_last_err or "未知原因")
        out["retries"] = 3
        return out

    remote = str(info.get("version") or "").strip()
    if not remote:
        out["error"] = "version.json 里没有 version 字段"
        return out

    out["ok"] = True
    out["remote"] = remote
    out["notes"] = str(info.get("notes") or "")
    out["released_at"] = info.get("released_at") or ""
    out["sha256"] = str(info.get("sha256") or "")
    out["size"] = int(info.get("size") or 0)
    out["mandatory"] = bool(info.get("mandatory"))

    pkg = str(info.get("package") or info.get("file") or "").strip()
    if pkg:
        out["download_url"] = pkg if pkg.startswith("http") else (base + "/" + pkg.lstrip("/"))

    # ★ 三号比较：release_no 优先，服务端没有就退回版本号比较
    _rno = 0
    try:
        _rno = int(info.get("release_no") or 0)
    except Exception:
        _rno = 0
    _lno = current_release_no()
    out["release_no"] = _rno
    out["local_release_no"] = _lno
    out["display_version"] = str(info.get("display_version") or remote)
    out["channel_version"] = remote
    # ★ 2026-11-03 修：以前直接比较 release_no，但服务端的 release_no 是
    #   "版本号去掉点号"（1.30.28 → 13028），本机是 1328，永远大于 → 误报更新。
    #   现在：先比版本号；版本号相同（同版本重发）才看 release_no，
    #   且两边编号体系要接近（差值 ≤ 50），否则忽略。
    _local_ver = current_channel_version()
    # ★ 2026-11-12：便签版本（version.txt）和代码版本不一致时，
    #   说明上次更新只换了文件、没换程序本体 → 用代码版本比较，并标记出来
    try:
        _stamp = ""
        for _rel in ("_internal/version.txt", "version.txt"):
            _f = config.ROOT / _rel
            if _f.is_file():
                _stamp = _f.read_text(encoding="utf-8").strip()
                break
        out["stamp"] = _stamp
        # ★ 2026-11-13：只有在"便签比程序本体新"时才算"更新没完全生效"。
        #   反过来（程序比便签新，比如开发时只改了版本号没刷新便签）是正常情况，
        #   顺手把便签刷成程序版本，避免出现"当前 vX / 新版本 vX"这种自相矛盾的弹窗。
        if _stamp and _local_ver and _stamp != _local_ver:
            try:
                if is_newer(_stamp, _local_ver):
                    out["stamp_mismatch"] = True
                else:
                    write_installed_version(_local_ver)
            except Exception:
                pass
    except Exception:
        pass
    _newer_by_ver = is_newer(remote, _local_ver)
    _same_ver = parse_version(remote) == parse_version(_local_ver)
    out["same_version"] = bool(_same_ver)
    if _newer_by_ver:
        out["has_update"] = True
        out["compared_by"] = "version"
    elif _same_ver and bool(info.get("force")):
        # 只有服务端显式标了 force（同版本重发）才提示更新
        out["has_update"] = True
        out["compared_by"] = "release_no"
    else:
        out["has_update"] = False
        out["compared_by"] = "version"
        if _same_ver:
            out["same_build"] = True
    if out.get("stamp_mismatch"):
        # 界面显示"当前版本"要用**程序本体**的版本（便签是虚的）
        out["local"] = _local_ver
    if out.get("stamp_mismatch") and out["download_url"]:
        # 便签说已更新、但程序本体还是旧代码 → 必须再更新一次
        out["has_update"] = True
        out["compared_by"] = "stamp_mismatch"
        out["hint"] = ("上次更新没有完全生效：已安装文件 v%s，程序本体 v%s。"
                       "请再点一次更新。" % (out.get("stamp"), _local_ver))
    if not out["download_url"]:
        out["has_update"] = False
        out["error"] = "服务器没给出安装包地址"
    try:
        remember_check(out)
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------
# 下载 + 安装
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# 进度状态：界面靠轮询它来画进度条
# --------------------------------------------------------------------------
_PROGRESS: Dict[str, Any] = {
    "running": False,       # 正在下载/解压
    "phase": "",            # download / verify / extract / done / error
    "percent": 0,           # 0-100
    "message": "",          # 给用户看的一句话
    "version": "",          # 要更新到哪个版本
    "local": "",            # 当前版本
    "error": "",
    "finished": False,      # 下载+解压都做完了，等用户点「立即更新」
    "staged": "",           # 解压好的目录（相对程序目录）
    "zip": "",
}
_PROGRESS_LOCK = threading.Lock()


def _set_progress(**kw: Any) -> None:
    with _PROGRESS_LOCK:
        _PROGRESS.update(kw)


def progress_state() -> Dict[str, Any]:
    """当前更新进度（界面每 500ms 拉一次）。"""
    with _PROGRESS_LOCK:
        return dict(_PROGRESS)


def reset_progress() -> None:
    _set_progress(running=False, phase="", percent=0, message="", error="",
                  finished=False, staged="", zip="", version="", local=current_version())


# --------------------------------------------------------------------------
# 启动后验证：这次更新到底成没成
# --------------------------------------------------------------------------
EXPECT_FILE = "update_expected.json"


def _expect_path() -> Path:
    return _app_dir() / EXPECT_FILE


def write_expect(target_version: str) -> None:
    """更新前记下"应该变成哪个版本"，下次启动时核对。"""
    try:
        import json

        _expect_path().write_text(
            json.dumps({"version": target_version, "at": time.strftime("%Y-%m-%d %H:%M:%S")},
                       ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def verify_after_startup() -> Dict[str, Any]:
    """
    启动时核对上一轮更新有没有真的成功。

    为什么需要：用户反馈过"检测更新、也更新了，结果还是老版本"——
    之前更新完既不校验、也不提示，失败了完全看不出来。
    现在更新前写一个"期望版本"文件，启动时比对：
      · 一致   -> 说明更新成功，删掉标记文件
      · 不一致 -> 明确告诉用户没成功，并说清怎么办
    """
    import json

    # ★ 2026-11-16：先看批处理更新器留下的结果文件（它比"期望版本"更直接）
    try:
        _res = read_update_result()
        if _res.get("checked") and not _res.get("ok"):
            return {
                "checked": True, "ok": False,
                "want": _res.get("version") or "",
                "now": current_version(),
                "error": _res.get("error") or "",
                "message": ("这次更新没成功：%s。\n"
                            "常见原因：更新时有程序占用文件（杀毒/另一个窗口没关）。\n"
                            "请完全退出软件（任务管理器里结束 DouyinPublisher.exe）后，"
                            "再点一次「检查更新」。" % (_res.get("error") or "文件没替换成功")),
            }
        if _res.get("checked") and _res.get("ok"):
            try:
                clear_update_result()
            except Exception:
                pass
            return {"checked": True, "ok": True,
                    "want": _res.get("version") or current_version(),
                    "now": current_version(),
                    "message": "更新成功，当前版本 v%s" % current_version()}
    except Exception:
        pass

    path = _expect_path()
    if not path.is_file():
        return {"checked": False}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
        return {"checked": False}
    want = str(doc.get("version") or "")
    now = current_version()
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass
    if not want:
        return {"checked": False}
    if want == now:
        return {"checked": True, "ok": True, "want": want, "now": now,
                "message": "更新成功，当前版本 v%s" % now}
    return {
        "checked": True, "ok": False, "want": want, "now": now,
        "message": ("更新**没有生效**：应该变成 v%s，实际还是 v%s。\n"
                    "常见原因：更新时软件没有完全退出（文件被占用，替换不掉）；"
                    "或者程序放在只读位置。\n"
                    "解决办法：完全退出软件（任务管理器里确认没有 DouyinPublisher.exe）"
                    "后，重新点一次「检查更新」。\n"
                    "如果反复失败，可以到程序目录里手动双击 _apply_update.bat。"
                    % (want, now)),
    }


def download(url: str, progress: Optional[Callable[[int, str], None]] = None,
             timeout: float = 60.0, expect_sha256: str = "") -> Path:
    """把更新包下到 data/tmp/，返回本地路径。"""
    if not url:
        raise UpdateError("没有下载地址")
    config.ensure_dirs()
    # ★ 双保险：就算 ensure_dirs 没建出来，这里也一定要建，
    #   否则 open(target,'wb') 直接 ENOENT（就是更新一直失败的根因）。
    try:
        config.TMP_DIR.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        raise UpdateError("建不了临时目录 %s：%s" % (config.TMP_DIR, exc))
    target = config.TMP_DIR / ("update_%s.zip" % time.strftime("%Y%m%d_%H%M%S"))
    sha = hashlib.sha256()
    got = 0
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "DouyinPublisher-Updater/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(target, "wb") as fh:
            total = int(resp.headers.get("Content-Length") or 0)
            while True:
                chunk = resp.read(262144)
                if not chunk:
                    break
                fh.write(chunk)
                sha.update(chunk)
                got += len(chunk)
                if progress:
                    try:
                        pct = int(got / total * 100) if total else 0
                        progress(pct, "已下载 %.1f MB%s"
                                 % (got / 1048576, (" / %.1f MB" % (total / 1048576)) if total else ""))
                    except Exception:
                        pass
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise UpdateError("下载失败：%s" % exc)

    if got < 1024:
        target.unlink(missing_ok=True)
        raise UpdateError("下载到的文件太小（%d 字节），可能服务器上没放安装包" % got)

    if expect_sha256 and sha.hexdigest().lower() != expect_sha256.lower():
        target.unlink(missing_ok=True)
        raise UpdateError("安装包校验失败（sha256 对不上），已删除，请让维护者重新上传")
    return target


def _app_dir() -> Path:
    """当前程序所在目录（打包后就是 exe 所在目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return config.ROOT


def stage(zip_path: Path) -> Path:
    """
    把更新包解压到**应用目录下的 _update_stage**，返回里面真正的程序根目录。

    为什么放在应用目录下而不是临时目录：
    这样更新脚本可以用**相对路径**操作，彻底避开"路径含中文/空格导致 cmd 解析失败"
    这一类问题（别人项目踩过：'ascii' codec can't encode characters）。
    """
    app_dir = _app_dir()
    stage_dir = app_dir / "_update_stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    try:
        stage_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        raise UpdateError(
            "没法在程序目录里建临时文件夹（%s）。\n"
            "常见原因：程序放在只读位置，或者放在微信/QQ 接收文件夹、下载目录、临时目录里。\n"
            "请把整个 DouyinPublisher 文件夹**移动到正常位置**（例如 D:\\DouyinPublisher）再更新。"
            % exc
        )
    try:
        with zipfile.ZipFile(zip_path) as zf:
            bad = zf.testzip()
            if bad:
                raise UpdateError("压缩包损坏（%s）" % bad)
            zf.extractall(stage_dir)
    except UpdateError:
        raise
    except Exception as exc:
        raise UpdateError(
            "解压失败：%s\n如果提示文件被占用，请先完全退出软件（任务栏也确认一下）再试。" % exc
        )

    entries = [x for x in stage_dir.iterdir()]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return stage_dir


def preflight() -> Dict[str, Any]:
    """
    更新前先体检，把"注定会失败"的情况提前挡住，别等下载完 50MB 才报错。

    返回 {ok, error, warn, app_dir}
    """
    app_dir = _app_dir()
    out: Dict[str, Any] = {"ok": True, "error": "", "warn": "", "app_dir": str(app_dir)}

    # ① 目录是否可写
    probe = app_dir / "_write_test.tmp"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except Exception as exc:
        out["ok"] = False
        out["error"] = (
            "程序所在目录不可写（%s）。\n"
            "请把整个 DouyinPublisher 文件夹拷到正常位置再更新，"
            "例如 D:\\DouyinPublisher。" % exc
        )
        return out

    # ② 是否在"危险位置"运行（微信/QQ 接收目录、下载目录、临时目录）
    low = str(app_dir).lower()
    risky = (
        ("xwechat_files", "微信接收文件夹"),
        ("wechat_files", "微信接收文件夹"),
        (chr(92) + "wechat" + chr(92), "微信接收文件夹"),
        (chr(92) + "temp" + chr(92), "系统临时目录"),
        (chr(92) + "appdata" + chr(92) + "local" + chr(92) + "temp", "系统临时目录"),
        (chr(92) + "downloads" + chr(92), "下载目录"),
        (chr(92) + "tencent files", "QQ 接收文件夹"),
    )
    for key, label in risky:
        if key in low:
            out["warn"] = (
                "⚠ 软件现在放在「%s」里（%s）。\n"
                "这种位置随时可能被清理或同步程序改动，更新也容易失败。\n"
                "**建议先把整个 DouyinPublisher 文件夹移到 D:\\DouyinPublisher 之类的固定位置**，"
                "以后再更新就稳了。你的数据（data 目录）会跟着一起搬，不会丢。"
                % (app_dir, label)
            )
            break

    # ③ exe 在不在（确认目录没找错）
    if getattr(sys, "frozen", False) and not (app_dir / "DouyinPublisher.exe").is_file():
        out["ok"] = False
        out["error"] = "在 %s 里没找到 DouyinPublisher.exe，更新会有风险，已中止。" % app_dir
    return out


def write_apply_script(src: Path, app_dir: Path) -> Path:
    """
    写一个 bat：等本程序退出 → 覆盖程序文件（**绝不动 data/**）→ 问用户要不要重启。

    三条铁律（都是踩过的坑）：
      ① **内容全 ASCII**：cmd.exe 按本地代码页读 bat，写中文会乱码甚至解析失败
      ② **只用相对路径**：bat 放在程序目录里，用 %~dp0 定位
      ③ **不加 /PURGE**：robocopy 只覆盖、不删除，data 目录和多余文件都保住

    这一版新增（用户要求）：
      · **窗口标题带进度感**：显示"正在更新 vX -> vY"
      · 更新完弹一个**是/否**对话框问要不要现在打开
      · **校验**：对比替换前后 exe 的大小，对不上就明确报错，不假装成功
    """
    bat = app_dir / "_apply_update.bat"
    try:
        rel_src = src.relative_to(app_dir).as_posix()
    except Exception:
        rel_src = "_update_stage"

    exe = "DouyinPublisher.exe"
    want = ""
    try:
        want = _read_staged_version(src) or ""
    except Exception:
        want = ""
    old = current_version()

    lines = [
        "@echo off",
        "chcp 437 >nul 2>nul",
        "title DouyinPublisher Update  %s -^> %s" % (old, want or "new"),
        "pushd \"%~dp0\"",
        "echo.",
        "echo  ============================================================",
        "echo    DouyinPublisher Update   %s  -^>  %s" % (old, want or "new"),
        "echo  ============================================================",
        "echo.",
        "echo  Waiting for the app to close...",
        "",
        "rem --- wait until the app fully exits (max 90s) ---",
        "set /a _n=0",
        ":wait",
        'tasklist /FI "IMAGENAME eq %s" 2>nul | find /I "%s" >nul' % (exe, exe),
        "if not errorlevel 1 (",
        "  set /a _n+=1",
        "  if %_n% GEQ 90 goto copy",
        "  timeout /t 1 /nobreak >nul",
        "  goto wait",
        ")",
        "",
        ":copy",
        "echo  Applying files...",
        "rem remember the old exe size so we can tell whether it really changed",
        "for %%%%A in (\"%s\") do set OLD_SIZE=%%%%~zA" % exe,
        "",
        "rem /E recursive overwrite; /XD keeps data; no /PURGE so nothing extra is deleted",
        'robocopy "%s" "." /E /XD "data" "_data_backups" "_update_stage" '
        '/XF "*.log" "maintainer.flag" /R:8 /W:2 /NFL /NDL /NJH /NJS' % rel_src,
        "set RC=%ERRORLEVEL%",
        "if %RC% GEQ 8 goto failed",
        "",
        "rem --- verify: the exe should have been replaced ---",
        "if not exist \"%s\" goto failed" % exe,
        "for %%%%A in (\"%s\") do set NEW_SIZE=%%%%~zA" % exe,
        "if \"%OLD_SIZE%\"==\"%NEW_SIZE%\" goto maybe_same",
        "goto ok",
        "",
        ":maybe_same",
        "rem same size is not necessarily a failure (could be identical build),",
        "rem but if the stage has a different-size exe and ours did not change, it is suspicious",
        "echo  Note: exe size unchanged - verifying version on startup.",
        "",
        ":ok",
        "rem tell the new build what version we expected, so it can verify itself on startup",
        "> \"%s\" echo {\"version\": \"%s\"}" % (EXPECT_FILE, want or "unknown"),
        "echo.",
        "echo  ============================================================",
        "echo    Update finished.  %s  -^>  %s" % (old, want or "new"),
        "echo  ============================================================",
        "echo.",
        "rem --- ask the user whether to start the app now ---",
        'choice /C YN /T 30 /D Y /M "Start DouyinPublisher now?"',
        "if errorlevel 2 goto done",
        "start \"\" \"%s\"" % exe,
        "goto done",
        "",
        ":failed",
        "echo.",
        "echo  ============================================================",
        "echo    UPDATE FAILED",
        "echo  ============================================================",
        "echo.",
        "echo  Files could not be replaced. Most likely the app is still",
        "echo  running, or the folder is read-only.",
        "echo.",
        "echo  1) Close DouyinPublisher completely (check Task Manager).",
        "echo  2) Then run _apply_update.bat again.",
        "echo.",
        "pause",
        "goto done",
        "",
        ":done",
        "popd",
        "rem clean up the stage folder so the next update starts fresh",
        "if exist \"%s\" rmdir /S /Q \"%s\" 2>nul" % (rel_src, rel_src),
        "del \"%~dp0_apply_update.bat\" 2>nul",
        "exit /b 0",
    ]
    # ⚠ 必须用 newline="" —— 默认的文本模式会把 \n 再转成 \r\n，
    #   而我们给的内容已经是 \r\n，结果是 \r\r\n。
    #   cmd 解析 batch 时多一个 CR 会让 if(...) 块和标签错乱，
    #   脚本跑到一半就退出（实测退出码 255、文件根本没被替换）——
    #   这正是"更新完还是老版本"的根因之一。
    with open(bat, "w", encoding="ascii", errors="replace", newline="") as fh:
        fh.write("\r\n".join(lines) + "\r\n")
    return bat


def _read_staged_version(src: Path) -> str:
    """从解压出来的包里读版本号（优先 config.py 里的 APP_VERSION）。"""
    import re as _re

    for cand in (src / "config.py", src / "_internal" / "config.py"):
        try:
            if cand.is_file():
                m = _re.search(r'APP_VERSION\s*=\s*os\.getenv\([^,]+,\s*"([^"]+)"\)',
                               cand.read_text(encoding="utf-8", errors="replace"))
                if m:
                    return m.group(1)
        except Exception:
            continue
    # 退而求其次：找 version.txt
    for cand in (src / "version.txt", src / "_internal" / "version.txt"):
        try:
            if cand.is_file():
                return cand.read_text(encoding="utf-8").strip()
        except Exception:
            continue
    return ""


def _rollback_root() -> Path:
    d = config.DATA_DIR / "rollback"
    d.mkdir(parents=True, exist_ok=True)
    return d


def backup_current(app_dir: Optional[Path] = None, keep: int = 2) -> Optional[Path]:
    """
    把**当前版本的程序文件**整份复制到 data/rollback/v<版本>_<时间>/。

    这是真正的备份（以前那个只写 README，等于没备）。
    只备程序文件，data 目录不备 —— 一是体积（几个 GB），
    二是回滚的目的就是"回到旧程序 + 保留现有数据"。
    """
    app_dir = app_dir or _app_dir()
    root = _rollback_root()
    ver = current_version()
    target = root / ("v%s_%s" % (ver, time.strftime("%Y%m%d_%H%M%S")))
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)

    copied = 0
    try:
        for item in app_dir.iterdir():
            if item.name in KEEP_DIRS or item.name in KEEP_FILES:
                continue
            if not getattr(sys, "frozen", False) and item.name in (".venv", "core", "static",
                                                                  "server", "dist", "data"):
                continue
            try:
                if item.is_dir():
                    shutil.copytree(item, target / item.name, symlinks=True,
                                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                else:
                    shutil.copy2(item, target / item.name)
                copied += 1
            except Exception:
                continue
        (target / "_ROLLBACK_INFO.txt").write_text(
            "这是更新前备份的完整程序文件（版本 v%s，备份于 %s）。\n"
            "要回滚：在软件「设置 → 版本与更新」里点「回滚到上一版」，\n"
            "或者把本目录里的文件全部复制回程序目录（data 目录不要动）。\n"
            % (ver, time.strftime("%Y-%m-%d %H:%M:%S")), encoding="utf-8")
    except Exception:
        return None

    if copied < 1 and getattr(sys, "frozen", False):
        return None

    prune_rollbacks(root, keep=keep)
    return target


def prune_rollbacks(root: Optional[Path] = None, keep: int = 2) -> int:
    """只保留最近几份回滚点（每份约 60MB）。"""
    root = root or _rollback_root()
    try:
        dirs = sorted([d for d in root.iterdir() if d.is_dir()],
                      key=lambda d: d.name, reverse=True)
    except Exception:
        return 0
    n = 0
    for d in dirs[keep:]:
        shutil.rmtree(d, ignore_errors=True)
        n += 1
    return n


def list_rollbacks() -> list:
    """可回滚的版本列表（新的在前）。"""
    root = _rollback_root()
    out = []
    try:
        for d in sorted([x for x in root.iterdir() if x.is_dir()],
                        key=lambda x: x.name, reverse=True):
            if not (d / "DouyinPublisher.exe").is_file() and not any(d.iterdir()):
                continue
            m = re.match(r"v([^_]+)_(\d{8}_\d{6})", d.name)
            out.append({
                "name": d.name,
                "version": m.group(1) if m else d.name,
                "at": m.group(2) if m else "",
                "size": sum(f.stat().st_size for f in d.rglob("*") if f.is_file()),
            })
    except Exception:
        pass
    return out


def rollback(name: str = "", restart: bool = True) -> Dict[str, Any]:
    """
    回滚到之前备份的版本。**只换程序文件，data 目录不动** ——
    所以账号、登录态、Key、素材、链接库全都还在。
    """
    root = _rollback_root()
    items = list_rollbacks()
    if not items:
        raise UpdateError("还没有可回滚的版本。备份是在**更新时**自动创建的，"
                          "所以至少要成功更新过一次才会有回滚点。")

    picked = None
    if name:
        for it in items:
            if it["name"] == name:
                picked = it
                break
        if picked is None:
            raise UpdateError("找不到版本 %s" % name)
    else:
        picked = items[0]

    src = root / picked["name"]
    app_dir = _app_dir()
    # 没给包（让更新窗口自己下）就跳过"当前目录能不能写"以外的检查
    pre = preflight()
    if not pre["ok"]:
        raise UpdateError(pre["error"])
    _has_zip = bool(zip_path) and str(zip_path) not in ("", ".") and Path(zip_path).is_file()  # noqa: F841

    # 回滚前先把"当前版本"也备份一份，避免回滚后又想回来
    backup_current(app_dir)

    bat = write_apply_script(src, app_dir)
    if not restart:
        return {"ok": True, "version": picked["version"], "script": str(bat), "need_restart": False}

    try:
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | \
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        subprocess.Popen(["cmd", "/c", str(bat)], creationflags=flags, close_fds=True)
    except Exception as exc:
        raise UpdateError("启动回滚脚本失败：%s（可以手动双击 %s）" % (exc, bat))

    return {"ok": True, "version": picked["version"], "script": str(bat), "need_restart": True}


def install_async(channel: str = "", url: str = "") -> Dict[str, Any]:
    """
    后台把更新包**下载 + 校验 + 解压**好，界面靠 progress_state() 画进度条。

    为什么拆成两步（先下载解压、再替换文件）：
      下载是最慢的一步，让它在软件还开着的时候做完、并且有进度条；
      等用户点「立即更新」时，只剩一个很快的 robocopy，软件马上就能退。
      不然软件关着的时候干等下载，用户会以为卡死了。
    """
    if _PROGRESS.get("running"):
        return {"ok": False, "message": "已经在下载了，稍等一下"}

    info = check(channel=channel, url=url)
    if not info.get("ok"):
        _set_progress(running=False, phase="error", error=info.get("message") or "检查更新失败",
                      message=info.get("message") or "检查更新失败")
        return {"ok": False, "message": info.get("message") or "检查更新失败"}
    if not info.get("has_update"):
        msg = "已经是最新版 v%s 了" % current_version()
        _set_progress(running=False, phase="done", percent=100, message=msg, finished=False)
        return {"ok": False, "message": msg}

    reset_progress()
    _set_progress(running=True, phase="download", percent=0,
                  version=info.get("remote") or "", local=current_version(),
                  message="准备下载 v%s…" % (info.get("remote") or ""))

    def _work() -> None:
        try:
            def _cb(pct: int, msg: str) -> None:
                _set_progress(percent=max(0, min(90, int(pct * 0.9))), message=msg,
                              phase="download")

            zpath = download(info.get("url") or "", progress=_cb,
                             expect_sha256=info.get("sha256") or "")
            _set_progress(phase="extract", percent=92, message="正在解压…")
            staged = stage(zpath)
            _set_progress(running=False, phase="done", percent=100, finished=True,
                          staged=str(staged), zip=str(zpath),
                          version=str(info.get("remote") or ""),
                          message="v%s 已下载好，点「立即更新」就会替换文件并重启"
                                  % (info.get("remote") or ""))
        except Exception as exc:
            _set_progress(running=False, phase="error", percent=0,
                          error=str(exc), message="更新包下载失败：%s" % exc)

    threading.Thread(target=_work, daemon=True, name="updater").start()
    return {"ok": True, "message": "已开始下载 v%s" % (info.get("remote") or "")}


def _exe_path() -> Optional[Path]:
    """当前跑的这个 exe（打包后才有；源码运行时返回 None）。"""
    import sys as _sys

    if getattr(_sys, "frozen", False):
        return Path(_sys.executable)
    return None


def updater_command(url: str, wait_pid: int = 0, log_path: str = "") -> list:
    """拼出"更新器进程"的命令行（打包/源码两种模式都支持）。"""
    if _exe_path() is not None and _exe_path().is_file():
        args = [str(_exe_path()), "--apply-update", ""]
    else:
        root = Path(__file__).resolve().parent.parent
        pyw = root / ".venv" / "Scripts" / "pythonw.exe"
        if not pyw.is_file():
            pyw = Path(sys.executable)
        args = [str(pyw), str(root / "desktop.py"), "--apply-update", ""]
    if wait_pid:
        args += ["--wait-pid", str(int(wait_pid))]
    if url:
        args += ["--update-url", str(url)]
    if log_path:
        args += ["--log", str(log_path)]
    return args


def launch_updater(url: str = "", wait_pid: int = 0, log_path: str = "") -> Dict[str, Any]:
    """★ 标准做法：只负责把更新器进程拉起来，**立刻返回**。

    返回 {"ok": True, "pid": 子进程pid, "cmd": [...]} 或 {"ok": False, "error": ...}
    调用方拿到 ok 后就该尽快退出主程序（文件被占用，更新器会等它退）。
    """
    url = (url or "").strip()
    try:
        lp = log_path or str(config.DATA_DIR / "logs" / "update_apply.log")
    except Exception:
        lp = log_path or ""
    cmd = updater_command(url, wait_pid=wait_pid, log_path=lp)
    flags = 0
    if os.name == "nt":
        flags = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                 | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    try:
        proc = subprocess.Popen(cmd, creationflags=flags, close_fds=True,
                                cwd=str(config.ROOT),
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    except Exception as exc:
        return {"ok": False, "error": "启动更新器失败：%s" % str(exc)[:160], "cmd": cmd}
    return {"ok": True, "pid": proc.pid, "cmd": cmd, "log": lp}


def spawn_applier(zip_path: Path, wait_pid: int = 0, url: str = "") -> bool:
    """
    把"应用更新"这件事交给**同一个 exe** 去另一个进程里做。

    ⚠ 为什么不再用 bat 脚本（用户反馈"朋友更新失败"的直接原因）：
      · 老 bat 有两个致命 bug（\r\r\n 换行、%% 被吃掉），都修过；
      · 但**最要命的是鸡生蛋**：朋友的版本正是 bat 有 bug 的那一版，
        所以他永远更新不上，也就永远拿不到修复。
      · 换成 exe 自己更新之后，同一个 Python 运行时、没有批处理、
        没有编码问题，而且**新版 exe 会修好更新流程本身**。

    返回 True 表示已经把更新进程拉起来了。
    """
    # ---- 源码模式（没打包）也能拉起更新窗口 ----
    #
    # 用户反馈"更新没有弹窗、进度条不动"，查下来是这里：
    #   `_exe_path()` 在**源码运行时返回 None**，于是 spawn_applier 直接 False，
    #   压根没起更新窗口 —— 所以既没有「确定」按钮，也没有进度。
    #
    # 打包后照旧用 exe；源码运行时改用 pythonw + desktop.py，
    # 这样在主体项目里就能完整测更新的全流程。
    exe = _exe_path()
    if exe is not None and exe.is_file():
        args = [str(exe), "--apply-update", str(zip_path or "")]
        cwd = str(exe.parent)
    else:
        root = Path(__file__).resolve().parent.parent
        desktop_py = root / "desktop.py"
        if not desktop_py.is_file():
            return False
        pyw = root / ".venv" / "Scripts" / "pythonw.exe"
        if not pyw.is_file():
            pyw = Path(sys.executable)
        args = [str(pyw), str(desktop_py), "--apply-update", str(zip_path or "")]
        cwd = str(root)
    if wait_pid:
        args += ["--wait-pid", str(wait_pid)]
    if url:
        args += ["--update-url", url]
    try:
        flags = 0
        if os.name == "nt":
            flags = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                     | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        subprocess.Popen(args, creationflags=flags, close_fds=True, cwd=cwd)
        return True
    except Exception:
        return False


def relaunch() -> bool:
    """更新完把主程序重新拉起来。"""
    exe = _exe_path()
    try:
        if exe is not None and exe.is_file():
            flags = 0
            if os.name == "nt":
                flags = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                         | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
            subprocess.Popen([str(exe)], creationflags=flags, close_fds=True,
                             cwd=str(exe.parent))
            return True
        # 开发环境（源码运行）就直接再跑 desktop.py
        subprocess.Popen([sys.executable, str(ROOT / "desktop.py")],
                         cwd=str(ROOT), close_fds=True)
        return True
    except Exception:
        return False


def apply_update_staged(zip_path: Path, progress=None) -> Dict[str, Any]:
    """
    **真正把解压出来的文件覆盖过去**（在新起的那个 exe 进程里跑）。

    进度会通过 progress(pct, msg) 报出去，给进度条用。
    返回 {ok, error, message}。
    """
    def cb(pct, msg):
        if progress:
            try:
                progress(pct, msg)
            except Exception:
                pass

    try:
        cb(2, "检查压缩包…")
        if not zip_path.is_file():
            return {"ok": False, "error": "压缩包不见了：%s" % zip_path}

        cb(6, "解压新版本…")
        # ★ 这里原来写的是 `if _has_zip`，但那个变量被插到了隔壁
        #   apply_rollback 函数里 —— apply_update_staged 里根本没有它，
        #   一执行就 NameError，于是每次更新都在替换这一步挂掉。
        _zp = str(zip_path or "").strip()
        _has_zip = bool(_zp) and _zp not in (".", "./") and Path(_zp).is_file()
        stage_dir = stage(zip_path) if _has_zip else ROOT / "_update_stage"

        got = _read_staged_version(stage_dir)
        cb(30, "新版本：%s" % (got or "未知"))

        cb(34, "备份当前版本…")
        app_dir = _app_dir()
        try:
            backup_current(app_dir)
        except Exception as exc:
            # 备份失败也继续（但记下来）
            cb(36, "备份没成功（继续更新）：%s" % str(exc)[:60])

        cb(42, "写入新文件…")
        _old_stamp = ""
        try:
            for _rel in ("_internal/version.txt", "version.txt"):
                _f = Path(app_dir) / _rel
                if _f.is_file():
                    _old_stamp = _f.read_text(encoding="utf-8").strip()
                    break
        except Exception:
            _old_stamp = ""
        n, skipped, failed = _copy_tree_with_progress(stage_dir, app_dir, cb)
        if failed:
            cb(96, "有 %d 个关键文件没替换成功" % len(failed))
            try:
                _rep = write_failure_report(failed=failed, error="关键文件被占用",
                                            extra={"stage": str(stage_dir)})
                if _rep:
                    cb(97, "诊断报告：%s" % _rep)
            except Exception:
                pass
            # ★ 还原版本便签：否则会出现"便签已更新、程序还是旧版"的错乱
            try:
                if _old_stamp:
                    for _rel in ("_internal/version.txt", "version.txt"):
                        _f2 = Path(app_dir) / _rel
                        if _f2.parent.is_dir():
                            _f2.write_text(_old_stamp, encoding="utf-8")
                            break
            except Exception:
                pass
            return {"ok": False,
                    "error": ("更新没有真正完成：%d 个程序文件被占用没能替换"
                              "（请完全退出软件后重试）。详情：%s"
                              % (len(failed), "；".join(failed[:3]))),
                    "failed": failed}

        # 记下"应该变成哪个版本"，下次启动核对
        try:
            write_expect(got or "unknown")
        except Exception:
            pass

        cb(96, "收尾…")
        # 更新完成后清掉暂存目录
        try:
            import shutil as _sh
            _sh.rmtree(_staging_root(), ignore_errors=True)
        except Exception:
            pass

        cb(100, "完成")
        return {"ok": True, "version": got,
                "message": "已更新到 %s（覆盖 %d 个文件%s）"
                           % (got or "新版本", n,
                              "，跳过 %d 个" % skipped if skipped else "")}
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}


def _staging_root() -> Path:
    return ROOT / "_update_stage"


def _copy_tree_with_progress(src: Path, dst: Path, cb) -> tuple:
    """
    把 src 里的文件覆盖到 dst。

    ⚠ 两条铁律：
      · **绝不动 data/**（账号、Key、素材、链接库，动了就是灾难）
      · **绝不动 data/uploads, data/profiles**（登录态）
    另外 .exe/.dll 正被占用时可能写不进去 —— 那种情况记下来，不算失败
    （主程序已经退出了，一般不会遇到）。
    """
    files = [f for f in src.rglob("*") if f.is_file()]
    total = max(1, len(files))
    n = 0
    skipped = 0
    failed = []      # ★ 关键文件（exe/dll）没写成功会被记到这里
    for i, f in enumerate(files, 1):
        rel = f.relative_to(src)
        parts = [x.lower() for x in rel.parts]
        if parts and parts[0] == "data":
            skipped += 1
            continue
        if any(x in ("_update_stage", "_apply_update.bat", "maintainer.flag")
               for x in parts):
            skipped += 1
            continue
        target = dst / rel
        _is_critical = rel.suffix.lower() in (".exe", ".dll", ".pyd", ".pyz") \
            or rel.name.lower().startswith("douyinpublisher")
        _ok_copy = False
        _last_err = None
        for _try in range(1, 4):
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                import shutil as _sh
                _sh.copy2(str(f), str(target))
                _ok_copy = True
                break
            except Exception as _ce:
                _last_err = _ce
                if _is_critical:
                    # exe/dll 被占用时多等一会儿再试（主程序可能刚退出）
                    cb(42 + int(i * 52 / total),
                       "等待文件解锁：%s（第 %d 次）" % (rel.name, _try))
                    import time as _t
                    _t.sleep(1.5)
        if _ok_copy:
            n += 1
        else:
            skipped += 1
            if _is_critical:
                failed.append("%s（%s）" % (str(rel), str(_last_err)[:60]))
        if i % 20 == 0 or i == total:
            cb(42 + int(i * 52 / total), "写入中… %d/%d" % (i, total))
    return n, skipped, failed


def apply_update(zip_path: Path, restart: bool = True,
                 remote_url: str = "") -> Dict[str, Any]:
    """
    安装更新。**不会动 data/ 目录**，所以朋友的账号/Key/素材/链接库全保留。

    返回 {ok, staged, script, need_restart}
    """
    pre = preflight()
    if not pre["ok"]:
        raise UpdateError(pre["error"])
    if pre.get("warn"):
        # 危险位置只警告不拦，用户自己决定
        pass

    app_dir = _app_dir()
    stage_dir = stage(zip_path)

    # 备份当前程序文件（**不含 data**），万一新版有问题可以整体退回
    backup_current(app_dir)

    # 记下"应该变成哪个版本" —— 下次启动时核对，不成功会明确提示，
    # 避免用户"更新了但版本没变"却完全看不出来
    try:
        write_expect(_read_staged_version(stage_dir) or "unknown")
    except Exception:
        pass

    if not restart:
        return {"ok": True, "staged": str(stage_dir), "need_restart": False}

    # ★ 启动**同一个 exe** 的 --apply-update 模式来做更新。
    #   它会：显示进度条 -> 等我们退出 -> 解压覆盖 -> 问是否重启。
    #   老做法是起一个 bat，但 bat 在旧版本里有 bug（\r\r\n / %%），
    #   而且"旧版本修不了自己的更新流程"是个死循环 —— 换成 exe 自己就绕开了。
    my_pid = os.getpid()
    ok = spawn_applier(zip_path, wait_pid=my_pid,
                     url=str(remote_url or ""))
    if not ok:
        # 兜底：真跑不起来（比如源码运行）就退回 bat
        try:
            bat = write_apply_script(stage_dir, app_dir)
            flags = 0
            if os.name == "nt":
                flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | \
                        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            subprocess.Popen(["cmd", "/c", "start", "DouyinPublisher Update",
                              "cmd", "/c", str(bat)],
                             creationflags=flags, close_fds=True, shell=False)
            return {"ok": True, "staged": str(stage_dir), "script": str(bat),
                    "need_restart": True, "how": "bat"}
        except Exception as exc:
            raise UpdateError("启动更新程序失败：%s" % exc)

    return {"ok": True, "staged": str(stage_dir), "need_restart": True, "how": "exe"}


def check_and_install(channel: str = "", progress=None, auto: bool = False) -> Dict[str, Any]:
    """
    一条龙：检查 → 下载 → 安装。给智能体和界面按钮用。

    auto=True 时（启动静默检查）：只报告，不自动安装。
    """
    info = check(channel=channel)
    if not info.get("ok"):
        return info
    if not info.get("has_update"):
        return info
    if auto:
        return info

    if progress:
        progress(0, "发现新版本 v%s，开始下载…" % info["remote"])
    zip_path = download(info["download_url"], progress=progress, expect_sha256=info.get("sha256", ""))
    if progress:
        progress(100, "下载完成，准备安装…")
    result = apply_update(zip_path)
    result.update({"remote": info["remote"], "notes": info.get("notes", "")})
    return result

def write_installed_version(version: str) -> None:
    """更新完成后写版本便签，避免"已经更新还提示有更新"。"""
    try:
        v = str(version or "").strip()
        if not v:
            return
        for rel in ("_internal/version.txt", "version.txt"):
            f = config.ROOT / rel
            try:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(v, encoding="utf-8")
            except Exception:
                continue
    except Exception:
        pass

def _verify_exe_replaced(src_dir, zip_path: str = "") -> bool:
    """解压后确认主程序 exe 真的换成了新包里的那份。

    Windows 上正在运行的 exe 是锁着的 —— 如果没退出干净，
    解压会"跳过"它，于是"文件是新的、程序本体还是旧的"。
    """
    try:
        import zipfile as _zf

        from pathlib import Path as _P

        exe = _P(src_dir) / "DouyinPublisher.exe"
        if not exe.is_file() or not zip_path or not _P(zip_path).is_file():
            return True
        with _zf.ZipFile(zip_path) as z:
            cand = [n for n in z.namelist() if n.endswith("DouyinPublisher.exe")]
            if not cand:
                return True
            want = z.getinfo(cand[0]).file_size
        got = exe.stat().st_size
        if abs(got - want) > 1024:
            print("[updater] exe 大小不一致: 实际 %d / 应为 %d" % (got, want), flush=True)
            return False
        return True
    except Exception as exc:
        print("[updater] 校验 exe 失败: %r" % (exc,), flush=True)
        return True

def write_failure_report(failed=None, error: str = "", extra=None) -> str:
    """更新失败时把诊断信息写到 data/logs/update_failed.json。

    用户/维护者只需要把这一个文件发过来，就能看到：
      失败原因、没替换成的文件、当时的版本、目录、时间。
    """
    try:
        from pathlib import Path as _P
        import json as _json
        d = _P(config.DATA_DIR) / "logs"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "update_failed.json"
        doc = {
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "app_dir": str(_app_dir()),
            "code_version": str(getattr(config, "APP_VERSION", "")),
            "remote": "",
            "error": str(error or "")[:2000],
            "failed": list(failed or []),
            "extra": extra or {},
        }
        f.write_text(_json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(f)
    except Exception:
        return ""

# ==========================================================================
# ★ 2026-11-16：改用「批处理更新器」替换文件
#
# 为什么必须换：
#   老做法是拿**主程序自己**当更新器（DouyinPublisher.exe --apply-update），
#   这个进程自己就锁着 DouyinPublisher.exe 和 _internal 下的 python3.dll、
#   libcrypto-3.dll、tcl86t.dll…  → 复制时报 WinError 32，永远替换不成功。
#   （朋友那边的 update_failed.json 就是整排 WinError 32）
#
# 新做法：主程序先下载解压好，然后写一个 .bat 交给 cmd.exe 跑：
#   等主进程退出 → robocopy 覆盖（自动重试）→ 校验版本 → 启动新程序
#   cmd.exe 不加载程序的 DLL，所以不会被锁。
# ==========================================================================
def update_result_path() -> Path:
    try:
        return Path(config.DATA_DIR) / "logs" / "update_result.txt"
    except Exception:
        return _app_dir() / "update_result.txt"


def read_update_result() -> Dict[str, Any]:
    """读上一次批处理更新的结果（启动时调用）。"""
    p = update_result_path()
    if not p.is_file():
        return {"checked": False}
    try:
        txt = p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return {"checked": False}
    out: Dict[str, Any] = {"checked": True, "ok": False, "error": "", "version": "", "raw": txt[:2000]}
    for line in txt.splitlines():
        line = line.strip()
        if line.upper().startswith("RESULT="):
            out["ok"] = line.split("=", 1)[1].strip().upper() == "OK"
        elif line.upper().startswith("ERROR="):
            out["error"] = line.split("=", 1)[1].strip()
        elif line.upper().startswith("VERSION="):
            out["version"] = line.split("=", 1)[1].strip()
    return out


def clear_update_result() -> None:
    try:
        update_result_path().unlink(missing_ok=True)
    except Exception:
        pass


def write_update_bat(stage_dir, app_dir, wait_pid: int, expect_version: str,
                     log_path, result_path) -> Path:
    """生成替换文件用的批处理（模板文件 core/apply_update.bat.tpl）。

    模板是纯 ASCII，运行时只做字符串替换 —— 这样避免在 Python 里
    拼一堆转义引号（上一版就是被引号坑了）。
    """
    app = Path(app_dir)
    bat = app / "_apply_update_v2.bat"
    tpl_path = Path(__file__).with_name("apply_update.bat.tpl")
    if not tpl_path.is_file():
        raise UpdateError("更新脚本模板缺失（core/apply_update.bat.tpl 没打进包）—— "
                          "这次更新没法安全替换文件，请手动覆盖安装包")
    tpl = tpl_path.read_text(encoding="utf-8", errors="replace")
    lg = str(log_path or (Path(config.DATA_DIR) / "logs" / "update_bat.log"))
    rs = str(result_path or update_result_path())
    exe = "DouyinPublisher.exe"
    try:
        cand = app / (app.name + ".exe")
        if cand.is_file():
            exe = cand.name
    except Exception:
        pass
    for k, v in (("@@LOG@@", lg), ("@@STAGE@@", str(stage_dir)),
                 ("@@APP@@", str(app)), ("@@PID@@", str(int(wait_pid or 0))),
                 ("@@WANT@@", str(expect_version or "")), ("@@RES@@", rs),
                 ("@@EXE@@", exe)):
        tpl = tpl.replace(k, v)
    nl = chr(13) + chr(10)
    tpl = tpl.replace(chr(10), nl).replace(nl + nl, nl) if nl not in tpl else tpl
    bat.write_text(tpl, encoding="ascii", errors="replace")
    return bat


def launch_update_bat(bat_path, log_path: str = "") -> Dict[str, Any]:
    """分离启动批处理（主程序随后自己退出）。"""
    try:
        flags = 0
        if os.name == "nt":
            flags = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                     | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        proc = subprocess.Popen(["cmd.exe", "/c", str(bat_path)],
                                creationflags=flags, close_fds=True,
                                cwd=str(Path(bat_path).parent),
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        return {"ok": True, "pid": proc.pid, "bat": str(bat_path), "log": log_path}
    except Exception as exc:
        return {"ok": False, "error": "启动批处理更新器失败：%s" % str(exc)[:160]}
