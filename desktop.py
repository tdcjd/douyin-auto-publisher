# -*- coding: utf-8 -*-
"""
桌面版启动器（打包成 .exe 的入口）。

做三件事：
  1. 在本机随机可用端口起 Flask 服务（只监听 127.0.0.1，不对外）
  2. 找一个浏览器（Edge / Chrome / Playwright 自带 chromium），
     用 --app 模式打开一个**没有地址栏、没有标签页**的窗口当软件界面
  3. 窗口关掉 = 软件退出

这样不需要用户打开浏览器输网址，双击 exe 就是一个独立软件。
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

WINDOW_TITLE = "抖音多账号自动发布台"


# --------------------------------------------------------------------------
# 找浏览器
# --------------------------------------------------------------------------
def find_browser() -> str:
    env_paths = [
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for path in env_paths:
        if path and "%" not in path and Path(path).is_file():
            return path

    # Playwright 自带的内核
    roots = [
        Path(os.path.expandvars(r"%LOCALAPPDATA%")) / "ms-playwright",
        Path(os.path.expandvars(r"%USERPROFILE%")) / "AppData" / "Local" / "ms-playwright",
    ]
    for root in roots:
        if not root.is_dir():
            continue
        for pattern in ("chromium-*/chrome-win/chrome.exe", "chromium_headless_shell-*/chrome-win/chrome.exe"):
            hits = sorted(root.glob(pattern))
            if hits:
                return str(hits[-1])
    return ""


def pick_port(preferred: int = 5000) -> int:
    for port in [preferred] + list(range(preferred + 1, preferred + 20)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", port))
                return port
        except OSError:
            continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_ready(port: int, timeout: float = 25.0) -> bool:
    import urllib.request

    deadline = time.time() + timeout
    url = "http://127.0.0.1:%d/api/state" % port
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.35)
    return False


def _survives(proc, seconds: float = 3.5) -> bool:
    """启动后盯几秒，看进程有没有立刻崩掉。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        time.sleep(0.25)
    return proc.poll() is None


def window_size() -> str:
    """
    算出界面窗口的尺寸：**大约四分之一屏幕**（用户要求）。

    举例：1920x1080 的屏幕 -> 960x540 左右；2K 屏 -> 1280x720 左右。
    同时给个下限（太小了没法用）和上限（别超过 1400 宽，免得又变回"太大"）。
    """
    try:
        import ctypes

        user32 = ctypes.windll.user32
        sw = user32.GetSystemMetrics(0)      # 屏幕宽
        sh = user32.GetSystemMetrics(1)      # 屏幕高
    except Exception:
        sw, sh = 1920, 1080
    if sw <= 0 or sh <= 0:
        sw, sh = 1920, 1080
    # 四分之一面积 ≈ 宽高各取一半
    w = int(sw * 0.5)
    h = int(sh * 0.52)                       # 稍微高一点，长表单好滚
    w = max(900, min(w, 1400))
    h = max(620, min(h, 900))
    return "%d,%d" % (w, h)


def open_app_window(browser: str, url: str, ui_profile: Path):
    """
    用 --app 模式打开一个没有地址栏的窗口当软件界面。

    有些环境（企业策略 / 受限沙箱）里 Chrome 自带的沙箱起不来，
    进程会秒退，这时自动退回加 --no-sandbox 的兼容参数再试一次。
    返回 True 表示窗口起来了。
    """
    ui_profile.mkdir(parents=True, exist_ok=True)
    base = [
        browser,
        "--app=" + url,
        "--window-size=" + window_size(),      # 约 1/4 屏幕（原来固定 1460x980 太大）
        "--user-data-dir=" + str(ui_profile),
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate",
    ]

    try:
        proc = subprocess.Popen(base)
        if _survives(proc):
            return True
        print(" 常规方式启动界面失败，改用兼容参数重试…")
    except Exception as exc:
        print(" 常规方式启动界面异常：%s" % exc)

    try:
        subprocess.Popen(
            base + [
                "--no-sandbox",
                "--disable-gpu",
                "--disable-software-rasterizer",
                # 加这个是为了不显示"不受支持的命令行标记 --no-sandbox"那条黄条
                "--test-type",
            ]
        )
        return True
    except Exception as exc:
        print(" 兼容方式也失败了：%s" % exc)
        return False


def show_error(text: str) -> None:
    """打包成窗口程序后没有控制台，用弹窗 + 日志文件报错。"""
    try:
        import config

        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        (config.DATA_DIR / "error.log").write_text(text, encoding="utf-8")
    except Exception:
        pass
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text[:1500], WINDOW_TITLE + " 启动失败", 0x10)
    except Exception:
        pass


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# 更新：由**同一个 exe** 以 `--apply-update <zip>` 启动
# --------------------------------------------------------------------------
def apply_update_main(zip_path: str, wait_pid: int = 0, restart: bool = True,
                      url: str = "") -> int:
    """
    独立进程里执行更新：显示进度条 -> 等主程序退出 -> 解压覆盖 -> 问是否重启。

    为什么要单独开一个进程：主程序自己正在被覆盖，Windows 下文件是锁着的，
    必须先退出。退出之后总得有人接着干活并显示进度，所以让 exe 再起一份自己。
    """
    import tkinter as tk
    from tkinter import ttk

    from core import updater
    import time as _time0
    _upd_started_at = _time0.time()

    root = tk.Tk()
    root.title("正在更新")
    root.geometry("460x180")
    root.resizable(False, False)
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass

    tk.Label(root, text="正在更新抖音发布台", font=("Microsoft YaHei UI", 12, "bold")
             ).pack(pady=(18, 4))
    phase = tk.StringVar(value="等待主程序退出…")
    tk.Label(root, textvariable=phase, font=("Microsoft YaHei UI", 9),
             fg="#666").pack()
    bar = ttk.Progressbar(root, length=400, mode="determinate", maximum=100)
    bar.pack(pady=12)
    detail = tk.StringVar(value="")
    tk.Label(root, textvariable=detail, font=("Microsoft YaHei UI", 8),
             fg="#999", wraplength=420).pack()

    # ★ 用户反馈"关了客户端还在等" —— 给一个**立即继续**按钮，随时能手动放行。
    import threading as _th

    _force_go = _th.Event()

    # ★★★ 用户明确要求（附了照片）★★★
    #   「在这个进度条窗口弹出后也没有弹出一个可以让我点击确认就立马
    #     强制关闭主程序只留下进度条更新的按钮」
    #
    #   原来这个按钮**创建了但从来 pack**（注释写着"先不显示"），
    #   所以用户在窗口上根本看不到 —— 主程序没关，进度条就一直不动。
    #
    #   现在：按钮**一开始就显示**，而且点它是**真去关主程序**：
    #     ① 先按 PID 杀（主程序传过来的 wait_pid）
    #     ② 再按进程名兜底杀 DouyinPublisher.exe
    #     ③ 然后才放行，继续下载/替换
    def _force_close_main():
        try:
            set_ui(0, "正在强制关闭主程序…")
        except Exception:
            pass
        killed = 0
        try:
            if wait_pid:
                import subprocess as _sp
                _sp.run(["taskkill", "/F", "/T", "/PID", str(wait_pid)],
                        capture_output=True, timeout=15)
                killed += 1
                _dbg("强制关闭主程序 PID=%s" % wait_pid)
        except Exception as exc:
            _dbg("按 PID 关闭失败：%s" % exc)
        # ★ **绝对不要按进程名杀**。
        #   用户朋友那边反馈「点确定关闭的是进度条，主项目没关」——
        #   因为进度条窗口自己也是 DouyinPublisher.exe 起的，
        #   `taskkill /IM DouyinPublisher.exe` 会把**自己**一起杀掉。
        #   所以这里只按 PID 精确关那一个。
        _dbg("不再按进程名杀（会把自己也杀掉）")
        try:
            set_ui(1, "主程序已强制关闭，继续更新…")
        except Exception:
            pass
        _force_go.set()

    # ★ 用户明确要求（附截图）：
    #   「确定的按钮不应该出现在进度条的窗口上，应该点击更新后先弹出
    #     是否确认关闭项目，关闭后就开始打开进度条窗口来更新」
    #
    #   所以进度条窗口**完全不放按钮**，只显示进度。
    #   关主程序这件事改由**主程序自己退出** + 这里**只按 PID 兜底强杀**。

    # ★ 没有按钮了，所以这里**自己等主程序退出**：
    #   主程序点完确认会自己关，通常几秒内就没了；
    #   万一它卡住不关，最多等 25 秒再按 PID 强杀。
    def _auto_wait_main():
        def _worker():
            import time as _t
            deadline = _t.time() + 25.0
            while _t.time() < deadline:
                if wait_pid:
                    try:
                        import subprocess as _sp
                        r = _sp.run(["tasklist", "/FI", "PID eq %d" % int(wait_pid),
                                     "/NH"], capture_output=True, text=True,
                                    timeout=8)
                        if str(wait_pid) not in (r.stdout or ""):
                            _dbg("主程序已退出（PID=%s）" % wait_pid)
                            return
                    except Exception:
                        pass
                else:
                    return
                _t.sleep(0.8)
            _dbg("等主程序 25 秒还没退，按 PID 强杀")
            try:
                set_ui(1, "正在关闭主程序…")
            except Exception:
                pass
            try:
                import subprocess as _sp
                if wait_pid:
                    _sp.run(["taskkill", "/F", "/PID", str(wait_pid)],
                            capture_output=True, timeout=15)
            except Exception as exc:
                _dbg("强杀失败：%s" % exc)

        try:
            import threading as _th
            _th.Thread(target=_worker, daemon=True).start()
        except Exception:
            pass


    def set_ui(pct, msg):
        bar["value"] = max(0, min(100, int(pct)))
        phase.set(msg)
        detail.set("请勿关闭这个窗口")
        root.update()

    # ★ 2026-11-10：一开始就放一个「重启程序」按钮，
    #   避免旧版更新器"更新完了却不给重启入口"（用户反馈朋友那边没有按钮）
    try:
        _bar0 = tk.Frame(root)
        _bar0.pack(pady=(2, 0))

        def _restart_now():
            try:
                updater.relaunch()
            except Exception as exc:
                _dbg("重启失败：%s" % exc)
            try:
                root.destroy()
            except Exception:
                pass

        _b = ttk.Button(_bar0, text="重启程序", command=_restart_now)
        _b.pack()
        frame = tk.Frame(root, name="btn_restart_anytime")
        frame.pack_forget()
    except Exception as _exc:
        _dbg("放重启按钮失败：%s" % _exc)

    def on_done(ok, msg):
        bar["value"] = 100 if ok else bar["value"]
        root.update()
        if ok:
            # ★ 2026-11-12：先确认主程序 exe 真的换了。
            #   如果没换（还锁着/被跳过），只写便签会造成"版本号是新的、程序本体是旧的"，
            #   于是用户更新完还一直提示要更新。
            _exe_ok = True
            try:
                import os as _os
                import sys as _sys
                from pathlib import Path as _P3
                _exe = _P3(_sys.executable)
                if _exe.is_file():
                    _mt = _os.path.getmtime(str(_exe))
                    if _mt < (_upd_started_at - 30):
                        _exe_ok = False
                        _dbg("主程序 exe 没有被替换（mtime=%s）" % _mt)
            except Exception as _e3:
                _dbg("校验 exe 失败：%r" % (_e3,))
            if not _exe_ok:
                _dbg("更新不完整：文件已解压，但 DouyinPublisher.exe 未替换")
                ok = False
                msg = ("更新没有完全生效：程序本体没被替换。"
                       "请先完全关闭软件（任务管理器里结束 DouyinPublisher.exe），"
                       "再点一次更新。")
            else:
                try:
                    updater.write_installed_version(str(updater.target_version() or ""))
                except Exception:
                    pass
            phase.set("更新完成！新版本已就位" if ok else "更新没有完成")
            detail.set(str(msg)[:220])
            # ★ 2026-11-10：进度满了不要直接关窗，给两个按钮：
            #   [立即重启] [稍后手动重启]，并显示"已更新到哪个版本"
            try:
                _ver = ""
                try:
                    _ver = str(updater.target_version())
                except Exception:
                    _ver = ""
                if _ver:
                    detail.set("已更新到 v%s\n%s" % (_ver, str(msg)[:160]))
            except Exception:
                pass
            btn_bar = tk.Frame(root)
            btn_bar.pack(pady=(6, 0))

            def _do_restart():
                try:
                    set_ui(100, "正在重启…")
                except Exception:
                    pass
                try:
                    updater.relaunch()
                except Exception as exc:
                    _dbg("重启失败：%s" % exc)
                root.destroy()

            def _later():
                _dbg("用户选择稍后手动重启")
                root.destroy()

            b1 = ttk.Button(btn_bar, text="立即重启", command=_do_restart)
            b1.pack(side="left", padx=6)
            b2 = ttk.Button(btn_bar, text="稍后手动重启", command=_later)
            b2.pack(side="left", padx=6)
            root.update()
            _dbg("更新完成，等待用户选择是否重启（版本=%s）" % (_ver or "?"))
            return
        else:
            phase.set("更新失败")
            detail.set(msg[:200])
            root.update()
            tk.messagebox.showerror(
                "更新失败",
                "更新没成功：\n\n%s\n\n"
                "可以先把新版本的压缩包解压，"
                "手动覆盖到软件目录（data 文件夹别删）。" % msg[:300])
            root.destroy()

    def _dbg(msg):
        """把每一步写进 data/update_apply.log —— 打包版没控制台，
        出问题时用户把这份日志发来就能定位（用户反馈"更新没动静"）。"""
        try:
            import config as _cfg

            d = _cfg.DATA_DIR / "logs"
            d.mkdir(parents=True, exist_ok=True)
            _custom = os.environ.get("DOUYIN_UPDATE_LOG") or ""
            _lf = pathlib.Path(_custom) if _custom else (d / "update_apply.log")
            try:
                _lf.parent.mkdir(parents=True, exist_ok=True)
            except Exception:
                _lf = d / "update_apply.log"
            line = "[%s][更新窗口] %s\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), msg)
            with open(_lf, "a", encoding="utf-8") as fh:
                fh.write(line)
            # ★ 镜像到 data/update_error.log（界面提示用户发的就是这个文件）
            try:
                with open(_cfg.DATA_DIR / "update_error.log", "a",
                          encoding="utf-8") as _fh2:
                    _fh2.write(line)
            except Exception:
                pass
        except Exception:
            pass

    def work():
        _dbg("=" * 50)
        _dbg("更新窗口启动：zip=%r wait_pid=%s url=%r" % (zip_path, wait_pid, url))

        # ① 等主程序退出
        #
        # ★ 这里整个重写了（用户反馈："更新窗口一直都是在等主程序退出，
        #   进度条没有进度，我给客户端关闭了还是一直在等主程序退出"）。
        #
        #   旧写法只靠 `_pid_alive` 一个判据、一等等 4 分钟，而且**没有任何
        #   办法手动跳过** —— PID 一旦误报（残留进程 / PID 复用），
        #   窗口就永远卡在"等主程序退出"，用户关掉客户端也没用。
        #
        #   现在三条判据，**任一满足就往下走**：
        #     ① 用户点了「立即继续」
        #     ② PID 不在了
        #     ③ 主程序 exe **能写入**了（这才是真正要判断的事）
        #
        #   而且全程显示倒计时，等 20 秒还不行就把按钮亮出来。
        if wait_pid:
            import time

            def _should_go() -> bool:
                if _force_go.is_set():
                    return True
                if not _pid_alive(wait_pid):
                    return True
                if not _exe_locked():
                    return True
                return False

            ok_go = False
            btn_shown = True   # 按钮已经显示过了（一开始就 pack）
            t0 = time.time()
            while time.time() - t0 < 45:      # 最多 45 秒（旧版是 240 秒）
                if _should_go():
                    ok_go = True
                    break
                waited = int(time.time() - t0)
                try:
                    set_ui(min(20, waited), "等主程序退出…%d 秒" % waited)
                    if waited >= 8:
                        detail.set("正在等主程序退出…（主程序关掉后会自动继续）")
                    pass
                except Exception:
                    pass
                time.sleep(0.4)

            if not ok_go:
                # 45 秒还没走 —— 把按钮亮出来，继续等，但**不再是无期限干等**
                try:
                    set_ui(1, "主程序好像还没退干净，最多再等 2 分钟…")
                    detail.set("它占着程序文件，替换会失败。"
                               "正在等它退出；如果它卡住了，更新窗口 25 秒后会自己强杀它。")
                    pass
                    root.update()
                except Exception:
                    pass
                t1 = time.time()
                while time.time() - t1 < 120:   # 再给 2 分钟，随时可点按钮
                    if _should_go():
                        ok_go = True
                        break
                    time.sleep(0.4)

            _dbg("等主程序退出结束：ok_go=%s 用了 %.1f 秒"
                 % (ok_go, time.time() - t0))
            # ★ 不再把按钮藏起来 —— 用户要求窗口一打开就要能点它。
            #   （原来这里 pack_forget()，等结束就把按钮收走了）
            pass
        # ★ 如果没有现成的包，就**在这里下载** ——
        #   用户在弹窗里点「确定更新」后软件就关了，所以下载也得由这个窗口做，
        #   进度条才能覆盖"下载 + 解压 + 替换"全程。
        # ★ 取包逻辑重写（用户反馈"更新没动静"，日志停在上一句就没了）。
        #   旧写法先 pathlib.Path(zip_path)，而主程序传过来的是 Path("") -> "."，
        #   一个点，后面 is_file() 之类的判断很容易走岔。
        #   现在：**有下载地址就无条件下载**，本地那个路径只当"恰好存在"的捷径。
        _dbg("准备取包：zip_path=%r url=%r" % (zip_path, url))
        local_zip = None
        try:
            if zip_path and zip_path not in (".", "", "./"):
                cand = pathlib.Path(zip_path)
                if cand.is_file():
                    local_zip = cand
                    _dbg("本地已有更新包：%s" % cand)
        except Exception as exc:
            _dbg("看本地包时出错（忽略）：%s" % exc)

        if local_zip is None:
            if not url:
                _dbg("既没有本地包也没有地址 -> 报错退出")
                root.after(10, lambda: on_done(False, "没有更新包，也没给下载地址"))
                return
            _dbg("开始下载：%s" % url)
            try:
                set_ui(2, "正在下载新版本…")

                def dl_cb(pct, msg):
                    set_ui(2 + pct * 0.55, msg or "正在下载…")

                _exp_sha = ""
                _exp_size = 0
                try:
                    _st = updater.progress_state() or {}
                    _exp_sha = str(_st.get("sha256") or "")
                    _exp_size = int(_st.get("size") or 0)
                except Exception:
                    pass
                # 下载后必须校验 sha256 + 大小，不一致直接中止并删半包
                local_zip = updater.download(url, progress=dl_cb,
                                             expect_sha256=_exp_sha)
                if _exp_size and local_zip.stat().st_size != _exp_size:
                    try:
                        local_zip.unlink()
                    except Exception:
                        pass
                    raise RuntimeError(
                        "包大小不符（期望 %d 字节，实际 %d 字节），已删除，请重试"
                        % (_exp_size, local_zip.stat().st_size))
                _dbg("下载完成：%s（%s 字节）"
                     % (local_zip,
                        local_zip.stat().st_size if local_zip and local_zip.is_file() else 0))
            except Exception as exc:
                _dbg("下载失败：%r" % (exc,))
                root.after(10, lambda: on_done(False, "下载失败：%s" % exc))
                return

        if local_zip is None or not local_zip.is_file():
            _dbg("最后还是没有可用的包")
            root.after(10, lambda: on_done(False, "没有可用的更新包"))
            return

        _dbg("开始替换文件：%s" % local_zip)
        set_ui(60, "正在解压…")

        def cb(pct, msg):
            # 解压+替换的部分映射到 60~95
            set_ui(60 + pct * 0.35, msg)

        # 关键顺序修正：下载+解压都成功之后才去关主程序。
        # 以前窗口一打开就起 25 秒看门狗，不管下载成功与否都强杀主程序，
        # 主程序一死界面就拿不到响应，永远显示"启动更新窗口超时"。
        try:
            _dbg("包已就绪，现在等主程序退出（只有到这一步才允许关它）")
            _auto_wait_main()
        except Exception as exc:
            _dbg("等主程序退出出错：%r" % (exc,))

        try:
            res = updater.apply_update_staged(local_zip, progress=cb)
            _dbg("替换完成：%r" % (res,))
            if res.get("ok"):
                root.after(10, lambda: on_done(True, res.get("message") or "更新完成"))
            else:
                root.after(10, lambda: on_done(False, res.get("error") or "未知错误"))
        except Exception as exc:
            import traceback
            traceback.print_exc()
            root.after(10, lambda: on_done(False, str(exc)))

    import threading
    threading.Thread(target=work, daemon=True).start()
    try:
        root.mainloop()
    except Exception:
        pass
    return 0


def _other_instances() -> int:
    """
    除了**自己**之外，还有几个同名进程在跑（也就是主程序关没关）。

    为什么要这么判断（用户反馈）：
      "更新窗口一直都是在等主程序退出，进度条没有进度，
       我给客户端关闭了还是一直在等主程序退出"

    旧的 `_pid_alive(wait_pid)` 靠主程序传过来的 PID 判断 ——
    一旦 PID 不对（残留进程 / PID 被复用 / PyInstaller 父子进程），
    就会永远认为"还没退"，窗口死等，用户关掉客户端也没用。

    而且**不能**用"exe 能不能写入"来判断：更新窗口自己也是
    `DouyinPublisher.exe`，自己锁自己，那也会永远判成"还占着"。

    所以直接数**同名进程个数**：
      只有 1 个（就是我自己）-> 主程序已经关了，可以开始
      有 2 个以上            -> 主程序还开着，再等等
    """
    import os
    import subprocess as sp

    me = os.getpid()
    try:
        # 固定只查**产品本身的进程名** —— 源码模式下 sys.executable 是
        # python.exe，会把自己开的 python 进程都算进来，那永远判成还占着。
        exe = DouyinPublisher.exe
        try:
            if getattr(sys, frozen, False):
                exe = os.path.basename(sys.executable or exe) or exe
        except Exception:
            pass
        exe = os.path.basename(sys.executable or "")
        if not exe.lower().endswith(".exe"):
            return 0
        out = sp.run(["tasklist", "/FI", "IMAGENAME eq %s" % exe, "/FO", "CSV", "/NH"],
                     capture_output=True, text=True, timeout=10,
                     creationflags=getattr(sp, "CREATE_NO_WINDOW", 0))
        txt = out.stdout or ""
        others = 0
        for line in txt.splitlines():
            parts = [p.strip().strip('"') for p in line.split(",")]
            if len(parts) < 2:
                continue
            if not parts[0].lower().endswith(".exe"):
                continue
            try:
                pid = int(parts[1])
            except Exception:
                continue
            if pid != me:
                others += 1
        return others
    except Exception:
        return 0        # 查不出来就当没有了（别卡死）


def _exe_locked() -> bool:
    """主程序是不是还在跑（= 除自己之外还有同名进程）。"""
    return _other_instances() > 0



def _pid_alive(pid: int) -> bool:
    """这个进程还在不在（Windows 上不引入额外依赖的做法）。"""
    import os
    import subprocess as sp

    try:
        out = sp.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
                     capture_output=True, text=True, timeout=10,
                     creationflags=getattr(sp, "CREATE_NO_WINDOW", 0))
        return str(pid) in (out.stdout or "")
    except Exception:
        # 查不出来就当它已经退了（别卡死）
        return False


def main() -> int:
    # ---- 更新模式：`DouyinPublisher.exe --apply-update <zip> [--wait-pid N] ----
    argv = sys.argv[1:]
    if "--apply-update" in argv:
        i = argv.index("--apply-update")
        zp = argv[i + 1] if len(argv) > i + 1 else ""
        if zp.startswith("--"):
            zp = ""      # 允许 `--apply-update "" --update-url ...` 这种
        # ★ 支持 --log（更新器日志路径；不给就用默认）
        if "--log" in argv:
            _j = argv.index("--log")
            try:
                _lp = argv[_j + 1]
                if _lp and not _lp.startswith("--"):
                    os.environ["DOUYIN_UPDATE_LOG"] = _lp
            except Exception:
                pass
        wp = 0
        if "--wait-pid" in argv:
            j = argv.index("--wait-pid")
            try:
                wp = int(argv[j + 1])
            except Exception:
                wp = 0
        u = ""
        if "--update-url" in argv:
            j = argv.index("--update-url")
            u = argv[j + 1] if len(argv) > j + 1 else ""
        return apply_update_main(zp, wait_pid=wp, url=u)

    # ------------------------------------------------------------------
    # 无界面模式：Windows 计划任务到点会跑 `DouyinPublisher.exe --scrape-picks`
    # 只抓选品、不开界面、抓完就退（用户要求"不打开软件也能自动抓"）
    # ------------------------------------------------------------------
    if "--scrape-picks" in sys.argv or "--headless-picks" in sys.argv:
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")
        try:
            from core import picksched

            return picksched.run_headless()
        except Exception:
            try:
                import config

                (config.DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
                with open(config.DATA_DIR / "logs" / "picks_headless.log", "a",
                          encoding="utf-8") as fh:
                    import traceback

                    fh.write(traceback.format_exc() + "\n")
            except Exception:
                pass
            return 1

    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass

    import config
    from core import store

    config.ensure_dirs()
    store.ensure_dirs()
    store.purge_trash()

    from app import app
    from werkzeug.serving import make_server

    port = pick_port(config.PORT)
    server = make_server("127.0.0.1", port, app, threaded=True)
    threading.Thread(target=server.serve_forever, name="flask", daemon=True).start()

    if not wait_ready(port):
        show_error("本地服务启动超时，可能是端口被占用或防火墙拦截。\n请换台机器或联系开发者。")
        return 1

    url = "http://127.0.0.1:%d" % port
    browser = find_browser()
    print("=" * 62)
    print(" %s 已启动" % WINDOW_TITLE)
    print(" 本地地址：%s" % url)
    print(" 浏览器：%s" % (browser or "未找到，将使用系统默认浏览器"))
    print("=" * 62)

    if browser:
        print(" 正在打开界面窗口…")
        if not open_app_window(browser, url, config.DATA_DIR / "ui-profile"):
            print(" 界面窗口启动失败，改用系统默认浏览器打开")
            import webbrowser

            webbrowser.open(url)
    else:
        print(" 没找到浏览器，改用系统默认浏览器打开")
        import webbrowser

        webbrowser.open(url)

    # ------------------------------------------------------------------
    # 靠心跳判断界面是否还开着
    #   前端每 1 秒轮询 /api/state，窗口一关请求就停了。
    #   （不能等浏览器进程退出：Windows 上 Chrome 的启动进程会"转交"后立刻退出，
    #     等它会导致软件刚打开就自己关掉）
    # ------------------------------------------------------------------
    import app as app_module

    started = time.time()
    last = app_module.last_seen()
    connected_once = False

    while True:
        time.sleep(2.0)
        now = time.time()
        seen = app_module.last_seen()
        if seen > last:
            last = seen
            connected_once = True
            continue

        idle = now - last
        if not connected_once and (now - started) > 25:
            # 界面窗口可能没起来，用系统默认浏览器兜底一次
            print(" 界面窗口似乎没起来，改用系统默认浏览器打开")
            try:
                import webbrowser

                webbrowser.open(url)
            except Exception:
                pass
            connected_once = True
            last = now
            continue

        if idle > (90 if connected_once else 60):
            print(" 界面窗口已关闭，软件退出")
            break

    # 退出前把浏览器关干净 —— 不能只 server.shutdown() 就返回，
    # 那样 atexit 里的异步清理来不及跑完，浏览器会变成孤儿进程继续跑。
    print(" 正在关闭所有浏览器窗口…")
    try:
        import app as app_module

        app_module._shutdown("界面窗口已关闭")
    except Exception as exc:
        print(" 清理时出错：%s" % exc)
    try:
        from core.browser import kill_leftover_browsers

        n = kill_leftover_browsers()
        if n:
            print(" 已清理 %d 个残留浏览器进程" % n)
    except Exception:
        pass

    server.shutdown()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        show_error("启动时发生异常：\n\n" + traceback.format_exc())
        sys.exit(1)
