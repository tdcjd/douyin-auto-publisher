# -*- coding: utf-8 -*-
"""
FFmpeg 视频优化 —— 代替「剪映」那套手工流程。

用户确认的规则：
  ① 音频来源：抖音分享链接（用 yt-dlp 下）
  ② 变速：**不变调**（atempo，音高不变）
  ③ 混音：**原视频静音，只留音频的声音**
  ④ 时长：**以音频为准** —— 视频变速去适配音频时长

所以一条命令搞定：
  ffmpeg -i 视频 -i 音频 \
    -filter_complex "[0:v]setpts=PTS*(音频时长/视频时长),scale=1080:-2,fps=60[v]" \
    -map "[v]" -map 1:a \
    -c:v libx264 -crf 18 -preset medium -c:a aac -b:a 192k -shortest 输出.mp4

注意：
  · **不 map 0:a**（视频原声）→ 原声自然被去掉
  · 视频时长按比例拉到和音频一样长 → 就是我们想要的"适配音频"
  · 音频完全不改（不 atempo）→ 音乐原样
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import config


class VideoOptError(Exception):
    """FFmpeg 优化失败。"""


def _log(msg: str) -> None:
    pass


# ---------------------------------------------------------------------------
# ffmpeg / ffprobe 路径
# ---------------------------------------------------------------------------
# ★ Windows 上跑 ffmpeg/ffprobe 必须加这个，否则会**弹出黑色控制台窗口**
#   （用户截图里那个标题是 ...data/bin/ffmpeg.exe 的黑窗口就是它）
_NO_WIN = 0x08000000 if __import__("os").name == "nt" else 0


def _run_hidden(cmd, timeout: float = 600, text: bool = True):
    """跑外部命令但**不弹任何窗口**。"""
    return subprocess.run(cmd, capture_output=True, text=text, timeout=timeout,
                          encoding="utf-8" if text else None,
                          errors="replace" if text else None,
                          creationflags=_NO_WIN)


def ffmpeg_exe() -> Path:
    """找 ffmpeg：data/bin → 打包内置 bin → PATH。"""
    cand = config.BIN_DIR / "ffmpeg.exe"
    if cand.is_file():
        return cand
    # ★ 打包后在 _internal/bin 里（data 目录会被用户清空/更新覆盖，这里更可靠）
    try:
        import sys as _sys
        base = Path(getattr(_sys, "_MEIPASS", "")) if getattr(_sys, "frozen", False) else Path()
        for d in ([base / "bin"] if str(base) else []):
            f = d / "ffmpeg.exe"
            if f.is_file():
                return f
    except Exception:
        pass
    import shutil as _sh

    p = _sh.which("ffmpeg")
    if p:
        return Path(p)
    raise VideoOptError("找不到 ffmpeg.exe（打包里/data/bin 里应该有）")


def ffprobe_exe() -> Path:
    cand = config.BIN_DIR / "ffprobe.exe"
    if cand.is_file():
        return cand
    # 有些包只有 ffmpeg，没有 ffprobe —— 用 ffmpeg -i 解析代替
    return Path()


def probe_duration(path: Path) -> float:
    """取媒体时长（秒）。有 ffprobe 用 ffprobe，没有就用 ffmpeg 的输出解析。"""
    if not path.is_file():
        return 0.0
    fp = ffprobe_exe()
    try:
        if fp and fp.is_file():
            r = subprocess.run(
                [str(fp), "-v", "error", "-show_entries", "format=duration",
                 "-of", "json", str(path)],
                capture_output=True, text=True, timeout=60,
                encoding="utf-8", errors="replace")
            if r.returncode == 0 and r.stdout:
                d = json.loads(r.stdout)
                return float((d.get("format") or {}).get("duration") or 0)
    except Exception:
        pass
    # 兜底：ffmpeg -i 的 stderr 里有 Duration: 00:00:15.03
    try:
        r = _run_hidden([str(ffmpeg_exe()), "-hide_banner", "-i", str(path)], timeout=60)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
        if m:
            h, mi, se = int(m.group(1)), int(m.group(2)), float(m.group(3))
            return h * 3600 + mi * 60 + se
    except Exception:
        pass
    return 0.0


# ---------------------------------------------------------------------------
# 音频下载（抖音分享链接 -> 本地音频）
# ---------------------------------------------------------------------------
async def extract_audio_via_browser(page, ctx, url: str,
                                  out_dir: Optional[Path] = None,
                                  log: Optional[Callable[[str], None]] = None,
                                  expect_author: str = "") -> Path:
    """
    用**项目自己的浏览器**（已登录的抖音号）打开视频页，把视频下下来，
    再用 ffmpeg 抽出音频轨。

    为什么不用 yt-dlp：抖音对 yt-dlp 要求"Fresh cookies"，
    实测导出的 cookies.txt 也过不去（yt-dlp 的 douyin 提取器对 cookie 很挑）。
    而我们自己的浏览器**就是登录状态**，直接取媒体地址最可靠。

    返回抽出来的音频文件路径（m4a）。
    """
    import asyncio

    lg = log or _log
    u = _normalize_media_url(url)
    if not u:
        raise VideoOptError("音频链接是空的")
    out = out_dir or config.UPLOAD_DIR
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")

    # ① 监听音频/视频响应
    grabbed = {"media": ""}
    try:
        page.on("response", lambda r: None)      # 占位，避免未定义
    except Exception:
        pass

    lg("  用浏览器打开视频页：%s" % u[:90])
    try:
        await page.goto(u, wait_until="domcontentloaded", timeout=60_000)
    except Exception as exc:
        lg("  打开视频页超时（继续）：%s" % str(exc)[:60])
    await asyncio.sleep(5.0)

    # ② 从 <video> 元素拿地址（★ 只认主播放器，排除侧栏/推荐流的长视频）
    media = ""
    _main_dur = 0.0
    try:
        _info = await page.evaluate(
            """() => {
              const vis = (el) => {
                const r = el.getBoundingClientRect();
                return r.width >= 120 && r.height >= 120;
              };
              // 侧栏 / 推荐 / 相关视频容器里的 video 一律不要
              const inSide = (el) => {
                let n = el;
                while (n && n !== document.body) {
                  const cls = String(n.className || '');
                  const id = String(n.id || '');
                  if (/sidebar|side-bar|related|recommend|comment|aside|list-item|xg-side/i
                        .test(cls + ' ' + id)) return true;
                  n = n.parentElement;
                }
                return false;
              };
              // 主播放器优先：data-e2e 标记
              const prefer = (el) => {
                let n = el;
                while (n && n !== document.body) {
                  const de = String(n.getAttribute && n.getAttribute('data-e2e') || '');
                  if (/feed-active-video|video-player|video-detail|play-video/i.test(de))
                    return true;
                  n = n.parentElement;
                }
                return false;
              };
              const cands = [];
              document.querySelectorAll('video').forEach((v) => {
                if (!vis(v)) return;
                if (inSide(v)) return;
                const src = v.currentSrc || v.src
                        || (v.querySelector('source') ? v.querySelector('source').src : '');
                if (!src || !/^https?:/.test(src)) return;
                const r = v.getBoundingClientRect();
                cands.push({
                  src: src,
                  area: r.width * r.height,
                  dur: isFinite(v.duration) ? v.duration : 0,
                  prefer: prefer(v) ? 1 : 0,
                  cx: r.left + r.width / 2
                });
              });
              if (!cands.length) return {src: '', dur: 0};
              cands.sort((a, b) => (b.prefer - a.prefer) || (b.area - a.area));
              return {src: cands[0].src, dur: cands[0].dur};
            }"""
        ) or {}
        media = str((_info or {}).get("src") or "").strip()
        _main_dur = float((_info or {}).get("dur") or 0)
    except Exception:
        media = ""
    except Exception:
        media = ""

    # ★ 2026-11-05：作者校验 —— 页面上的作者必须和目标号对得上
    if expect_author:
        try:
            _author = str(await page.evaluate(
                """() => {
                  const norm = (t) => (t || '').replace(/\\s+/g, '').trim();
                  const cands = [];
                  // 作品页作者一般在左侧/顶部：找带 @ 或 data-e2e 的作者名
                  document.querySelectorAll(
                    '[data-e2e*="user-name"], [data-e2e*="author"], a[href*="/user/"]'
                  ).forEach((el) => {
                    const t = norm(el.innerText);
                    if (t && t.length >= 2 && t.length <= 24) cands.push(t);
                  });
                  const h1 = document.querySelector('h1');
                  if (h1) {
                    const t = norm(h1.innerText);
                    if (t) cands.push(t);
                  }
                  return cands.join('|').slice(0, 200);
                }""" ) or "").strip()
            _want = str(expect_author or "").replace(" ", "").strip()
            _has = _author.replace(" ", "")
            if _want and _has and (_want not in _has) and (_has not in _want):
                raise VideoOptError(
                    "页面作者和目标号对不上（想要「%s」，页面是「%s」）"
                    % (_want, _author[:40]))
            lg("  作者校验通过：%s" % (_want or _author[:20]))
        except VideoOptError:
            raise
        except Exception:
            pass

    if not media:
        # ③ 退一步：页面里搜 media 地址
        try:
            media = str(await page.evaluate(
                """() => {
                  const hs = (document.documentElement.innerHTML || '');
                  const m = hs.match(/https?:\\/\\/[^"' ]+?\\/(?:video|media)\\/[^"' ]+/);
                  return m ? m[0].replace(/\\\\u002F/g, '/') : '';
                }"""
            ) or "").strip()
        except Exception:
            media = ""

    if not media:
        raise VideoOptError("视频页里没找到可下载的媒体地址")

    lg("  媒体地址：%s" % media[:100])

    # ④ 下载（用浏览器上下文，带登录态/防盗链）
    tmp_v = config.TMP_DIR / ("dl_%s.mp4" % stamp)
    try:
        resp = await ctx.request.get(media, timeout=60_000,
                                     headers={"Referer": u})
        if not resp.ok:
            raise VideoOptError("下载媒体失败：HTTP %d" % resp.status)
        data = await resp.body()
        if not data or len(data) < 10_000:
            raise VideoOptError("下载到的媒体太小（%d 字节）" % len(data or b""))
        tmp_v.parent.mkdir(parents=True, exist_ok=True)
        tmp_v.write_bytes(data)
        lg("  视频已下载：%.1f MB" % (len(data) / 1048576))
        # ★ 校验：下载到的视频时长要和页面主播放器一致，否则是抓错了视频
        try:
            _dl_dur = float(probe_duration(tmp_v) or 0)
        except Exception:
            _dl_dur = 0.0
        if _main_dur and _dl_dur and abs(_dl_dur - _main_dur) > 3.0:
            raise VideoOptError(
                "抓到的视频和页面播放器对不上（页面 %.1f 秒 / 下载 %.1f 秒）"
                % (_main_dur, _dl_dur))
        if _dl_dur > 150 and _main_dur <= 0:
            raise VideoOptError("疑似抓到非目标视频（时长 %.0f 秒）" % _dl_dur)
    except VideoOptError:
        raise
    except Exception as exc:
        raise VideoOptError("下载媒体出错：%s" % str(exc)[:120])

    # ⑤ 抽音频
    dst = out / ("music_%s.m4a" % stamp)
    cmd = [str(ffmpeg_exe()), "-hide_banner", "-y", "-i", str(tmp_v),
           "-vn", "-c:a", "aac", "-b:a", "256k", str(dst)]
    try:
        r = _run_hidden(cmd, timeout=300)
    except Exception as exc:
        raise VideoOptError("抽音频出错：%s" % str(exc)[:100])
    if r.returncode != 0 or not dst.is_file():
        raise VideoOptError("ffmpeg 抽音频失败：%s" % (r.stderr or "")[-300:])
    try:
        tmp_v.unlink()
    except Exception:
        pass
    lg("  音频已抽出：%s（%.2f 秒）" % (dst.name, probe_duration(dst)))
    return dst


def _normalize_media_url(url: str) -> str:
    """
    把各种抖音链接**统一成 yt-dlp 认识的地址**。

    用户实测反馈：
      粘贴 https://creator.douyin.com/creator-micro/work-management/
           work-detail/7699037472117886248?...  ->  Unsupported URL

    原因：yt-dlp 只认**公开的作品页**（douyin.com/video/<id>、v.douyin.com 短链等），
    不认「创作者中心 · 作品管理」这种后台地址。

    但那个链接里的数字就是**视频 ID**，可以直接换成标准视频页：
        https://www.douyin.com/video/7699037472117886248

    规则：
      ① 已经是 v.douyin.com / douyin.com/video/<id> / iesdouyin 的直接用
      ② creator.douyin.com 或 work-detail/<id> / modal_id=<id> -> 转成 /video/<id>
      ③ 其他（非抖音）原样返回，让 yt-dlp 自己试
    """
    u = (url or "").strip()
    if not u:
        return u

    # ① 已经是标准形式
    if re.search(r"douyin\.com/video/\d{8,}", u):
        return u
    if "v.douyin.com" in u or "iesdouyin.com" in u:
        return u

    # ② 从各种后台/弹窗链接里抽视频 id
    vid = ""
    for pat in (
        r"work-detail/(\d{8,})",
        r"[?&]modal_id=(\d{8,})",
        r"[?&]aweme_id=(\d{8,})",
        r"[?&]item_id=(\d{8,})",
        r"/video/(\d{8,})",
    ):
        m = re.search(pat, u)
        if m:
            vid = m.group(1)
            break
    if vid:
        return "https://www.douyin.com/video/%s" % vid

    # ③ 其他原样
    return u


def _profile_cookies_arg(account_id: str):
    """
    把某个账号的 Chrome 资料目录变成 yt-dlp 的 cookiesfrombrowser 参数。

    项目里每个账号是一套独立的 Chrome 资料：
        data/profiles/<账号id>/Local State
        data/profiles/<账号id>/Default/Network/Cookies
    这个结构正好就是 Chrome 的标准布局，所以 yt-dlp 能直接读。

    用户实测：抖音直接下载会报
        "Fresh cookies (not necessarily logged in) are needed"
    —— 用已登录的抖音号 cookie 就能过。
    """
    aid = (account_id or "").strip()
    if not aid:
        return None
    try:
        root = config.PROFILE_DIR / aid
        default = root / "Default"
        if not default.is_dir():
            return None
        if not (root / "Local State").is_file():
            return None
        # yt-dlp 的格式：("chrome", <profile 目录>, <keyring>, <container>)
        return ("chrome", str(default), None, None)
    except Exception:
        return None


def write_netscape_cookies(cookies, out_path: Path) -> bool:
    """
    把 Playwright 的 ctx.cookies() 写成 **Netscape cookies.txt**。

    为什么需要：新版 Chrome 的 cookie 是 app-bound 加密的，
    yt-dlp 的 cookiesfrombrowser 读不出来（实测报 Fresh cookies）。
    而 Playwright **本身就持有解密后的 cookie**（它就在那个浏览器里），
    导出成文件给 yt-dlp 用，就绕开了加密问题。
    """
    try:
        lines = [
            "# Netscape HTTP Cookie File",
            "# generated by DouyinPublisher",
            "",
        ]
        n = 0
        for c in (cookies or []):
            if not isinstance(c, dict):
                continue
            domain = c.get("domain") or ""
            if not domain:
                continue
            if not domain.startswith("."):
                domain = "." + domain
            flag = "TRUE" if domain.startswith(".") else "FALSE"
            path_ = c.get("path") or "/"
            secure = "TRUE" if c.get("secure") else "FALSE"
            expires = int(c.get("expires") or 0)
            if expires <= 0:
                expires = 0
            name = c.get("name") or ""
            value = c.get("value") or ""
            if not name or value in ("", None):
                continue
            lines.append("\t".join([domain, flag, path_, secure,
                                    str(expires), name, value]))
            n += 1
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return n > 0
    except Exception:
        return False


def download_audio(link: str, out_dir: Optional[Path] = None,
                   log: Optional[Callable[[str], None]] = None,
                   account_id: str = "",
                   cookiefile: str = "") -> Path:
    """
    用 yt-dlp 把链接里的音频下下来（转成 m4a/mp3）。

    用户选的是「抖音分享链接」，yt-dlp 支持抖音/快手/大多数站点。
    """
    lg = log or _log
    url = (link or "").strip()
    if not url:
        raise VideoOptError("音频链接是空的")
    if not re.match(r"^https?://", url):
        raise VideoOptError("音频链接不是 http(s) 开头：%s" % url[:60])

    # ★ 自动把「创作者中心 / 作品管理」这类后台链接转成标准视频页
    _raw = url
    url = _normalize_media_url(url)
    if url != _raw:
        lg("  链接已自动转换（yt-dlp 只认作品页）：")
        lg("    原：%s" % _raw[:90])
        lg("    新：%s" % url[:90])

    out = out_dir or (config.UPLOAD_DIR)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    tpl = str(out / ("music_%s_%%(id)s.%%(ext)s" % stamp))

    try:
        import yt_dlp
    except Exception as exc:
        raise VideoOptError("没装 yt-dlp（pip install yt-dlp）：%s" % exc)

    lg("  下载音频：%s" % url[:90])
    opts = {
        "format": "bestaudio/best",
        "outtmpl": tpl,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "retries": 3,
        "socket_timeout": 30,
        # 优先转 m4a（ffmpeg 原生支持，不用额外编码器）
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "m4a",
            "preferredquality": "192",
        }],
        "ffmpeg_location": str(ffmpeg_exe().parent),
    }
    # ★ 抖音必须带 cookie（不然报 Fresh cookies are needed）
    if cookiefile and Path(cookiefile).is_file():
        opts["cookiefile"] = str(cookiefile)
        lg("  用导出的 cookie 文件：%s" % Path(cookiefile).name)
    else:
        _ck = _profile_cookies_arg(account_id)
        if _ck:
            opts["cookiesfrombrowser"] = _ck
            lg("  用这个账号的登录 cookie：%s" % account_id)
        else:
            lg("  ⚠ 没拿到账号 cookie（可能没登录抖音号），抖音可能会拒绝下载")
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info is None:
                raise VideoOptError("yt-dlp 没拿到音频信息")
            title = info.get("title") or ""
            vid = info.get("id") or ""
            lg("  音频标题：%s" % (title or "(无)"))
    except VideoOptError:
        raise
    except Exception as exc:
        _m = str(exc)
        if "Fresh cookies" in _m or "cookies" in _m.lower():
            raise VideoOptError(
                "抖音要 cookie 才能下载音频。请确认选中的「抖音号」账号"
                "登录态还在（设置 -> 账号 -> 重新扫码），然后重试。"
                "原始错误：%s" % _m[:120])
        if "Unsupported URL" in _m:
            raise VideoOptError(
                "这个链接 yt-dlp 不认识。请用**抖音 App 分享出来的链接**"
                "（形如 https://v.douyin.com/xxxx/ ）或者作品页地址"
                "（https://www.douyin.com/video/数字）。你给的是：%s"
                % url[:80])
        raise VideoOptError("下载音频失败：%s" % _m[:160])

    # 找刚下下来的文件
    cands = sorted(out.glob("music_%s_*" % stamp),
                   key=lambda p: -p.stat().st_mtime)
    cands = [c for c in cands if c.is_file() and c.suffix.lower() in
             (".m4a", ".mp3", ".aac", ".opus", ".webm", ".mp4", ".wav")]
    if not cands:
        raise VideoOptError("下载完了但没找到音频文件")
    got = cands[0]
    lg("  音频已下载：%s（%.1f MB）" % (got.name, got.stat().st_size / 1048576))
    return got


# ---------------------------------------------------------------------------
# 核心：把视频变速适配音频 + 原声静音 + 1080P/60fps 导出
# ---------------------------------------------------------------------------
def probe_duration(video) -> float:
    """读视频时长（秒）。失败返回 0。"""
    try:
        r = _run_hidden([str(ffmpeg_exe()).replace("ffmpeg", "ffprobe"),
                         "-v", "error", "-show_entries", "format=duration",
                         "-of", "default=nw=1:nk=1", str(video)], timeout=60)
        return float(str(getattr(r, "stdout", "") or "0").strip() or 0)
    except Exception:
        pass
    # ffprobe 不在就退回 ffmpeg -i 解析
    try:
        r = _run_hidden([str(ffmpeg_exe()), "-hide_banner", "-i", str(video)],
                        timeout=60)
        txt = (getattr(r, "stderr", "") or "")
        import re
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", txt)
        if m:
            h, mi, se = m.groups()
            return int(h) * 3600 + int(mi) * 60 + float(se)
    except Exception:
        pass
    return 0.0


def fit_duration(video, target_seconds: float, head_seconds: float = 2.0,
                 out_path=None, log=None) -> Path:
    """
    把视频**精确变成 target_seconds 秒**。

    做法：
      前 head_seconds 秒保持原速；
      剩下的原视频（src - head）变速铺满（target - head）秒；
      两段拼起来 = 目标时长。
    """
    say = log or _log
    v = Path(video)
    if not v.is_file():
        return v
    target = float(target_seconds or 0)
    if target <= 0:
        return v
    src = probe_duration(video)
    if src <= 0:
        say("  ⚠ 读不出视频时长，跳过时长调整")
        return v
    # ★ 只差 20 毫秒以内才算“已经是目标”（以前 0.25 太松，7.98 就不管了）
    if abs(src - target) <= 0.005:
        say("  视频已经是 %.2f 秒，不用调整" % src)
        return v

    head = max(0.0, min(float(head_seconds or 0), src - 0.1, target - 0.1))
    tail_src = max(0.1, src - head)
    # 多铺 0.3 秒，再用 -t 精确裁到目标（避免帧取整导致差几十毫秒）
    tail_dst = max(0.1, (target - head) * 1.06 + 0.3)
    # stretch > 1 表示时间轴被拉长（画面变慢）
    stretch = tail_dst / tail_src

    out = Path(out_path) if out_path else (
        v.parent / ("fit_%s%s" % (time.strftime("%Y%m%d_%H%M%S"), v.suffix or ".mp4")))

    # ★ 必须用 split 复制两路，否则同一个输入被引用两次会出怪结果（实测时长不对）
    vf = (
        "[0:v]split=2[va][vb];"
        "[va]trim=0:{h},setpts=PTS-STARTPTS[v1];"
        "[vb]trim=start={h},setpts=(PTS-STARTPTS)*{f}[v2];"
        "[v1][v2]concat=n=2:v=1:a=0,fps=30[v]"
    ).format(h=round(head, 3), f=round(stretch, 6))
    # 音频：能拉伸就拉伸（atempo 0.5~2），拉不了就直接丢掉音频
    af = (
        "[0:a]asplit=2[aa][ab];"
        "[aa]atrim=0:{h},asetpts=PTS-STARTPTS[a1];"
        "[ab]atrim=start={h},asetpts=PTS-STARTPTS,atempo={t}[a2];"
        "[a1][a2]concat=n=2:v=0:a=1[a]"
    ).format(h=round(head, 3),
             t=round(max(0.5, min(2.0, 1.0 / stretch)), 4))

    base = [str(ffmpeg_exe()), "-hide_banner", "-y", "-i", str(v)]
    say("  把 %.2f 秒变成 %.2f 秒（前 %.1f 秒原速，后面 %.2f→%.2f 秒，"
        "放慢 ×%.2f）" % (src, target, head, tail_src, tail_dst, stretch))

    # ① 先试带音频
    cmd_audio = base + [
        "-filter_complex", vf + ";" + af,
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
        "-t", str(round(target, 3)),
        "-movflags", "+faststart", str(out),
    ]
    has_audio = False
    try:
        rp = _run_hidden([str(ffmpeg_exe()), "-hide_banner", "-i", str(v)],
                         timeout=60)
        has_audio = "Audio:" in (getattr(rp, "stderr", "") or "")
    except Exception:
        has_audio = False
    try:
        if not has_audio:
            raise RuntimeError("no-audio")
        r = _run_hidden(cmd_audio, timeout=900)
        if out.is_file() and out.stat().st_size > 10240:
            say("  ✅ 已生成指定时长版本：%s（%.1f MB）"
                % (out.name, out.stat().st_size / 1048576))
            return out
        err = (getattr(r, "stderr", "") or "")[-160:]
        say("  （带音频变速没成功，改成只处理画面：%s）" % err.strip()[:100])
    except Exception as exc:
        say("  （带音频变速出错：%s）" % str(exc)[:80])

    # ② 退路：只处理画面（丢掉音频）
    cmd_v = base + [
        "-filter_complex", vf,
        "-map", "[v]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-an",
        "-t", str(round(target, 3)),
        "-movflags", "+faststart", str(out),
    ]
    try:
        r2 = _run_hidden(cmd_v, timeout=900)
        if out.is_file() and out.stat().st_size > 10240:
            say("  ✅ 已生成指定时长版本（无声）：%s" % out.name)
            return out
        say("  ⚠ 时长调整失败：%s" % ((getattr(r2, "stderr", "") or "")[-140:]))
    except Exception as exc:
        say("  ⚠ 时长调整出错：%s" % str(exc)[:80])
    return v


def cut_watermark(video, out_path=None, log=None) -> Path:
    """
    只做两件事：**裁掉上下贴边**（豆包水印在那里）+ **补回 9:16**。

    为什么不复用 optimize()：optimize 要配音频、还受"勾没勾 FFmpeg 优化"影响，
    而水印是**必须**去掉的 —— 所以下载完就单独跑一次这个，几秒钟。
    """
    say = log or _log
    v = Path(video)
    if not v.is_file():
        return v
    try:
        import config as _cfg
        # ★ 只有在用户**勾了「裁剪去水印」**时才会走到这个函数，
        #   所以这里给一组默认比例，保证勾选后确实会裁；
        #   不勾的时候根本不会调用它（默认不裁）。
        top = float(getattr(_cfg, "WATERMARK_CROP_TOP", 0) or 0.06)
        bot = float(getattr(_cfg, "WATERMARK_CROP_BOTTOM", 0) or 0.085)
    except Exception:
        top, bot = 0.06, 0.085
    if not (0 <= top < 0.2 and 0 <= bot < 0.2 and (top or bot)):
        return v

    out = Path(out_path) if out_path else (
        v.parent / ("wmcut_%s%s" % (time.strftime("%Y%m%d_%H%M%S"), v.suffix or ".mp4")))
    keep = round(1 - top - bot, 4)
    vf = ("crop=iw:'trunc(ih*{k}/2)*2':0:'trunc(ih*{t}/2)*2',"
          "scale=-2:'trunc(iw*16/9/2)*2',"
          "crop='trunc(ih*9/16/2)*2':ih").format(k=keep, t=round(top, 4))
    cmd = [
        str(ffmpeg_exe()), "-hide_banner", "-y", "-i", str(v),
        "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-movflags", "+faststart",
        str(out),
    ]
    try:
        say("  裁掉上下水印并补回 9:16（上 %.1f%% / 下 %.1f%%）…"
            % (top * 100, bot * 100))
        r = _run_hidden(cmd, timeout=600)
        ok = out.is_file() and out.stat().st_size > 10240
        if not ok:
            err = (getattr(r, "stderr", "") or "")[-200:]
            say("  ⚠ 裁水印失败：%s" % err.strip()[:120])
            return v
        say("  ✅ 已生成无水印版：%s（%.1f MB）"
            % (out.name, out.stat().st_size / 1048576))
        return out
    except Exception as exc:
        say("  ⚠ 裁水印出错：%s" % str(exc)[:80])
        return v


def _mix_levels() -> "tuple[float, float]":
    """读设置：口播增益(dB) / 保留原声时原声比例（0~1）。"""
    gain, bg = 2.0, 0.35
    try:
        gain = float(getattr(config, "TTS_VOICE_GAIN_DB", 2.0))
        bg = float(getattr(config, "TTS_BG_GAIN", 0.35))
        from core import store as _store
        st = _store.load_settings() or {}
        if st.get("tts_gain_db") is not None:
            gain = float(st.get("tts_gain_db"))
        if st.get("tts_bg_gain") is not None:
            bg = float(st.get("tts_bg_gain"))
    except Exception:
        pass
    return max(-12.0, min(18.0, gain)), max(0.0, min(1.0, bg))


def _voice_chain(gain_db: float, loudnorm: bool = True) -> str:
    """口播音轨：先统一响度，再按设置增益，最后限幅防削顶。"""
    parts = []
    if loudnorm:
        # 不同音色/文案的原始响度差很多；统一到 -16 LUFS（语音常用）
        parts.append("loudnorm=I=-16:TP=-1.5:LRA=11")
    if abs(float(gain_db)) > 0.01:
        parts.append("volume=%.2fdB" % float(gain_db))
    parts.append("alimiter=limit=0.88:level=0")
    return ",".join(parts)


def optimize(video: Path, audio: Path, out_path: Optional[Path] = None,
             width: int = 1080, fps: int = 0, crf: int = 16,
             target_seconds: float = 0.0,
             keep_original: bool = False,
             log: Optional[Callable[[str], None]] = None) -> Path:
    """
    视频变速到音频时长 + 去掉原声 + 导出 1080P/60fps。

    返回导出文件路径。
    """
    lg = log or _log
    v = Path(video)
    a = Path(audio)
    if not v.is_file():
        raise VideoOptError("视频不存在：%s" % v)
    if not a.is_file():
        raise VideoOptError("音频不存在：%s" % a)

    dv = probe_duration(v)
    da = probe_duration(a)
    if dv <= 0:
        raise VideoOptError("读不出视频时长：%s" % v.name)
    if da <= 0:
        raise VideoOptError("读不出音频时长：%s" % a.name)

    # ────────────────────────────────────────────────────────────
    # 两种模式：
    #   A. target_seconds <= 0  -> 老逻辑：视频整体变速去适配**音频时长**
    #   B. target_seconds >  0  -> 新逻辑：成品就是 target 秒
    #        · 视频**前 N 秒（默认 3 秒）保持不变速**
    #        · 后面的部分变速，让总长正好等于 target
    #        · 音频**速度不变**，只截取/循环到 target 秒
    # ────────────────────────────────────────────────────────────
    target = float(target_seconds or 0)
    if target > 0:
        tmin = float(getattr(config, "FFMPEG_TARGET_MIN", 1.0))
        tmax = float(getattr(config, "FFMPEG_TARGET_MAX", 60.0))
        if target < tmin or target > tmax:
            raise VideoOptError("目标时长要在 %.0f~%.0f 秒之间（你填的是 %.2f）"
                                % (tmin, tmax, target))
        keep = float(getattr(config, "FFMPEG_KEEP_ORIGINAL_SECONDS", 2.0))
        # 视频比 keep 还短 / 目标比 keep 还短 -> 退回整体变速
        if dv <= keep + 0.05 or target <= keep + 0.05:
            ratio = target / dv
            lg("  视频 %.2f 秒 -> %.2f 秒（整体变速 x%.4f；"
               "视频太短或目标太短，不做分段）" % (dv, target, ratio))
        else:
            tail_src = dv - keep
            tail_len = target - keep
            ratio = tail_len / tail_src
            lg("  目标 %.2f 秒：前 %.2f 秒**保持不变速**，"
               "后面 %.2f 秒变速 x%.4f -> %.2f 秒"
               % (target, keep, tail_src, ratio, tail_len))
        lg("  音频 %.2f 秒：**速度不变**，%s到 %.2f 秒"
           % (da, "循环补满" if da < target else "截取前", target))
    else:
        ratio = da / dv
        lg("  视频 %.2f 秒 / 音频 %.2f 秒 -> 视频变速 x%.4f（适配音频）"
           % (dv, da, ratio))

    if out_path is None:
        out_path = config.UPLOAD_DIR / ("opt_%s.mp4" % time.strftime("%Y%m%d_%H%M%S"))
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()

    # ⚠ 用 -2 保持偶数宽高（H.264 要求）
    # ★ 用户要求（选 a）：**不放大**，保持源分辨率，只做"不超过 width"的收缩。
    #   以前固定 scale=1080:-2，把 720p 硬拉成 1080p，所以看着糊。
    #   trunc(...)+2 保证宽高都是偶数（H.264 要求）。
    # ★ 方案A：裁掉上下贴边的一条（水印就在那里，右下 / 左上都会出现）
    #   crop=w:h:x:y  →  宽不变、高留 (1-2*p)、y 往下偏 p（即切掉顶部 p）
    try:
        import config as _cfg
        _top = float(getattr(_cfg, "WATERMARK_CROP_TOP", 0) or 0)
        _bot = float(getattr(_cfg, "WATERMARK_CROP_BOTTOM", 0) or 0)
    except Exception:
        _top = _bot = 0.0
    if 0 <= _top < 0.2 and 0 <= _bot < 0.2 and (_top or _bot):
        _keep = round(1 - _top - _bot, 4)
        # ① 先裁掉上下贴边（水印在那里）
        # ② 再把画面补回 9:16：
        #    裁完高度变小 -> 按高度补足到 9:16（等比放大），
        #    然后**居中裁掉多出来的宽度**。
        #    这样既不拉伸变形，也不会出现上下黑边。
        _crop = (",crop=iw:'trunc(ih*{keep}/2)*2':0:'trunc(ih*{top}/2)*2'"
                 .format(keep=_keep, top=round(_top, 4))
                 + ",scale=-2:'trunc(iw*16/9/2)*2'"
                 + ",crop='trunc(ih*9/16/2)*2':ih")
    else:
        _crop = ""
    _scale = (_crop + ",scale='trunc(min({w},iw)/2)*2':-2:flags=lanczos"
              .format(w=width))
    # ★ 帧率跟随源：只有显式传了 fps>0 才插帧（硬插帧不会更清晰，只会摊薄码率）
    _fps = (",fps=%d" % fps) if fps and fps > 0 else ""
    # ★ 轻微锐化，补偿"压缩 + 二次编码"带来的软化
    _sharp = ",unsharp=5:5:0.6:5:5:0.0"
    _tail = _scale + _fps + _sharp

    # ★ 2026-11-17：混音电平（口播/目标音频提升，原声压低，限幅防削顶）
    _gain_db, _bg = _mix_levels()
    _vchain = _voice_chain(_gain_db, True)

    if target > 0 and dv > keep + 0.05 and target > keep + 0.05:
        # ── 模式 B：前 keep 秒原速 + 后面变速，总长 = target ──
        #   视频拆成两段再 concat；音频用 -stream_loop -1 循环输入，
        #   再用 atrim 截到 target（音频**不变速、不变调**）。
        fc = (
            "[0:v]trim=0:{keep},setpts=PTS-STARTPTS[v0];"
            "[0:v]trim={keep},setpts=PTS-STARTPTS,setpts=PTS*{ratio:.6f}[v1];"
            "[v0][v1]concat=n=2:v=1:a=0{tail}[v];"
            "[1:a]atrim=0:{target:.3f},asetpts=N/SR/TB,{voice}[a]"
        ).format(keep="%.3f" % keep, ratio=ratio, tail=_tail,
                 target=target, voice=_vchain)
        cmd = [
            str(ffmpeg_exe()), "-hide_banner", "-y",
            "-i", str(v),
            "-stream_loop", "-1", "-i", str(a),   # 音频不够长就循环
            "-filter_complex", fc,
            "-map", "[v]",
            "-map", "[a]",                        # 只取音频轨 -> 原声去掉
            "-t", "%.3f" % target,
            "-c:v", "libx264", "-preset", "slow", "-crf", str(crf),
            # ★ 画质拉满（用户要求"能到的最好"）
            "-profile:v", "high", "-level", "4.2",
            "-x264-params",
            "ref=4:bframes=3:me=umh:subme=7:trellis=2:8x8dct=1",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "256k",
            "-movflags", "+faststart",
            str(out),
        ]
    else:
        # ── 模式 A：整体变速适配音频（老行为）──
        vf = "setpts=PTS*%.6f%s" % (ratio, _tail)
        if keep_original:
            _fc = ("[0:v]%s[v];[0:a]volume=%.3f[bg];[1:a]%s[aud];"
                   "[bg][aud]amix=inputs=2:duration=first:dropout_transition=0:"
                   "normalize=0,alimiter=limit=0.95[a]"
                   % (vf, _bg, _vchain))
        else:
            _fc = "[0:v]%s[v];[1:a]%s[a]" % (vf, _vchain)
        cmd = [
            str(ffmpeg_exe()), "-hide_banner", "-y",
            "-i", str(v),
            "-i", str(a),
            "-filter_complex", _fc,
            "-map", "[v]",
            "-map", "[a]",
            "-c:v", "libx264", "-preset", "slow", "-crf", str(crf),
            # ★ 画质拉满（用户要求"能到的最好"）
            "-profile:v", "high", "-level", "4.2",
            "-x264-params",
            "ref=4:bframes=3:me=umh:subme=7:trellis=2:8x8dct=1",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "256k",
            "-shortest",                # 以短的为准（两个都已对齐）
            "-movflags", "+faststart",
            str(out),
        ]
    lg("  开始 FFmpeg 处理…（视频越长越慢，1 分钟视频约 1~2 分钟）")
    t0 = time.time()
    try:
        r = _run_hidden(cmd, timeout=1800)
    except subprocess.TimeoutExpired:
        raise VideoOptError("FFmpeg 超过 30 分钟还没跑完，已放弃")
    except Exception as exc:
        raise VideoOptError("调用 FFmpeg 失败：%s" % str(exc)[:120])

    if r.returncode != 0 or not out.is_file():
        tail = (r.stderr or "")[-600:]
        raise VideoOptError("FFmpeg 处理失败：%s" % tail)

    spent = time.time() - t0
    do = probe_duration(out)
    lg("  ✅ 处理完成：%s（%.2f 秒，%.1f MB，用了 %.0f 秒）"
       % (out.name, do, out.stat().st_size / 1048576, spent))

    # ★ 2026-10-30 用户要求：带音频融合的成品也**必须**正好是指定秒数（不能 7 秒）
    try:
        _tgt = float(target_seconds or 0)
        if _tgt > 0:
            _d = probe_duration(out)
            if _d <= 0 or abs(_d - _tgt) > 0.03:
                lg("  成品 %.2f 秒 ≠ 目标 %.2f 秒 —— 用变速拉齐" % (_d, _tgt))
                out2 = fit_duration(out, _tgt, 2.0, None, lg)
                _d2 = probe_duration(out2)
                lg("  校准后：%.2f 秒（目标 %.2f）" % (_d2, _tgt))
                out = out2
                # 还差 → 整段等比变速（最保险的一招）
                if abs(_d2 - _tgt) > 0.03 and _d2 > 0:
                    _k = _d2 / _tgt
                    _p3 = out.parent / ("fix_%s.mp4" % time.strftime("%Y%m%d_%H%M%S"))
                    lg("  再整段变速 ×%.4f → 目标 %.2f 秒" % (_k, _tgt))
                    rr = _run_hidden([
                        str(ffmpeg_exe()), "-hide_banner", "-y", "-i", str(out),
                        "-filter_complex",
                        "[0:v]setpts=PTS*%.6f[v];[0:a]atempo=%.4f[a]" % (_k, 1.0 / _k),
                        "-map", "[v]", "-map", "[a]",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                        "-t", str(round(_tgt, 3)),
                        "-movflags", "+faststart", str(_p3)], timeout=900)
                    if _p3.is_file() and _p3.stat().st_size > 10240:
                        _d3 = probe_duration(_p3)
                        lg("  最终：%.2f 秒（目标 %.2f）" % (_d3, _tgt))
                        if abs(_d3 - _tgt) <= 0.05:
                            out = _p3
    except Exception as _e:
        lg("  （时长最终校准失败：%s）" % str(_e)[:70])

    return out


def optimize_from_link(video: Path, link: str,
                       log: Optional[Callable[[str], None]] = None,
                       account_id: str = "",
                       cookiefile: str = "",
                       target_seconds: float = 0.0) -> Path:
    """一步到位：下载音频 -> 处理视频。target_seconds>0 时按"目标时长"模式。"""
    lg = log or _log
    audio = download_audio(link, log=lg, account_id=account_id,
                           cookiefile=cookiefile)
    return optimize(Path(video), audio, log=lg,
                    target_seconds=target_seconds)

def probe_size(path) -> tuple:
    """读视频宽高，读不到返回 (1080, 1920)。"""
    import re as _re
    import subprocess as _sp

    try:
        r = _sp.run([str(ffmpeg_exe()), "-hide_banner", "-i", str(path)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace")
        m = _re.search(r"Stream #0:0.*?(\d{2,5})x(\d{2,5})", r.stderr or "")
        if m:
            return (int(m.group(1)), int(m.group(2)))
    except Exception:
        pass
    return (1080, 1920)


def has_audio(path) -> bool:
    """有没有音轨。"""
    import subprocess as _sp

    try:
        r = _sp.run([str(ffmpeg_exe()), "-hide_banner", "-i", str(path)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace")
        return "Audio:" in (r.stderr or "")
    except Exception:
        return False

def fit_audio_to_duration(audio, seconds: float, out_path=None):
    """把音频变速到指定时长（只加速/减速，不改音调）。

    用户要求：口播语音比豆包视频长时，加快口播去适配视频时长。
    atempo 单次只支持 0.5~2.0，超出就串联多级。
    """
    import subprocess as _sp

    from pathlib import Path as _P

    a = _P(audio)
    target = float(seconds or 0)
    cur = probe_duration(a)
    if target <= 0.2 or cur <= 0.2:
        return a
    factor = cur / target                      # >1 表示要加速
    if abs(factor - 1.0) <= 0.02:
        return a
    chain = []
    f = factor
    while f > 2.0:
        chain.append("atempo=2.0")
        f /= 2.0
    while f < 0.5:
        chain.append("atempo=0.5")
        f /= 0.5
    chain.append("atempo=%.4f" % f)
    out = _P(out_path) if out_path else a.with_name(a.stem + "_fit.m4a")
    cmd = [str(ffmpeg_exe()), "-hide_banner", "-y", "-i", str(a),
           "-filter:a", ",".join(chain), "-vn",
           "-c:a", "aac", "-b:a", "192k", "-f", "mp4", str(out)]
    r = _sp.run(cmd, capture_output=True, timeout=900)
    if r.returncode != 0 or not out.is_file() or out.stat().st_size < 1000:
        raise VideoOptError("音频变速失败：%s" % (r.stderr or b"")[-300:])
    return out

def attach_audio(video, audio, out_path=None, keep_original: bool = False,
                 log=None):
    """把 audio 贴到 video 上：**视频画面原封不动**（-c:v copy），只换/混音频。

    用户要求：口播比视频长时加速口播去适配视频，视频时长不许变（15s 不能变 16s）；
    口播只读一遍，不循环。
    """
    import subprocess as _sp

    from pathlib import Path as _P

    lg = log or (lambda m: None)
    v = _P(video)
    a = _P(audio)
    dv = probe_duration(v)
    if dv <= 0.2:
        raise VideoOptError("视频时长读不出来：%s" % v.name)
    if not a.is_file():
        raise VideoOptError("音频不存在：%s" % a)
    da = probe_duration(a)
    if da > dv * 1.02:
        lg("  口播 %.2f 秒 > 视频 %.2f 秒 → 口播加速到视频时长（只读一遍）" % (da, dv))
    elif da < dv * 0.98:
        lg("  口播 %.2f 秒 < 视频 %.2f 秒 → 口播放慢补满（不循环）" % (da, dv))
    a2 = fit_audio_to_duration(a, dv)          # 只变速，长度对齐视频
    out = _P(out_path) if out_path else config.UPLOAD_DIR / (
        "av_%s.mp4" % time.strftime("%Y%m%d_%H%M%S"))

    gain_db, bg = _mix_levels()
    mix = bool(keep_original and has_audio(v))

    def _build(loudnorm: bool = True):
        voice = _voice_chain(gain_db, loudnorm)
        if mix:
            # 原声压低到 bg（默认 35%），口播统一响度后再加 gain，
            # 最后 alimiter 防削顶 —— 以前 amix 直接相加会削顶且口播被埋。
            fc = ("[0:a]volume=%.3f[bg];[1:a]%s[voice];"
                  "[bg][voice]amix=inputs=2:duration=first:"
                  "dropout_transition=0:normalize=0,"
                  "alimiter=limit=0.9:level=0[a]" % (bg, voice))
        else:
            fc = "[1:a]%s[a]" % voice
        return [str(ffmpeg_exe()), "-hide_banner", "-y",
                "-i", str(v), "-i", str(a2),
                "-filter_complex", fc,
                "-map", "0:v", "-map", "[a]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                "-t", "%.3f" % dv, "-movflags", "+faststart", str(out)]

    r = None
    for _loud in (True, False):
        try:
            if out.exists():
                out.unlink()
        except Exception:
            pass
        r = _sp.run(_build(_loud), capture_output=True, timeout=900)
        if (r.returncode == 0 and out.is_file()
                and out.stat().st_size >= 5000):
            break
    else:
        raise VideoOptError("贴音频失败：%s" % ((r.stderr if r else b"") or b"")[-300:])
    lg("  口播混音：口播 %+.1f dB%s，视频时长 %.2f 秒保持不变"
       % (gain_db,
          ("，原声 %.0f%%" % (bg * 100)) if mix else "，替换原声",
          dv))
    return out
