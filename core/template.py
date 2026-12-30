# -*- coding: utf-8 -*-
"""视频模板合成：把豆包生成的视频嵌进用户上传的模板中央的 16:9 区域。

模板长什么样：一整段 9:16 的视频，中间有个 16:9 的"画中画"位（比如白酒模板）。
做法：
  ① 自动找出模板里"会动的那个矩形"（对比两帧的差异区域）→ 得到画中画位置
  ② 把豆包的视频缩放裁切成该矩形的宽高，循环补足模板时长，overlay 上去
  ③ 音频：默认用豆包视频的声音（口播），模板音乐保留一点点当背景（可关）
"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Optional, Tuple

from core import videoopt


class TemplateError(RuntimeError):
    pass


def _ffmpeg() -> str:
    return str(videoopt.ffmpeg_exe())


def _log(msg: str) -> None:
    print("[template] %s" % msg, flush=True)


def _grab_frame(video: Path, at: float, out: Path) -> bool:
    cmd = [_ffmpeg(), "-hide_banner", "-y", "-ss", "%.2f" % max(0.0, at),
           "-i", str(video), "-frames:v", "1", str(out)]
    try:
        subprocess.run(cmd, capture_output=True, timeout=60)
        return out.is_file() and out.stat().st_size > 1000
    except Exception:
        return False


def _center_fallback(tpl: Path, lg: Callable[[str], None]) -> Tuple[int, int, int, int]:
    w, h = videoopt.probe_size(tpl)
    hw = int(w * 0.9)
    hh = int(hw * 9 / 16)
    if hh > h * 0.9:
        hh = int(h * 0.42)
        hw = int(hh * 16 / 9)
    x, y = int((w - hw) / 2), int((h - hh) / 2)
    lg("按居中 16:9 估算画中画：(%d,%d) %dx%d" % (x, y, hw, hh))
    return (x - x % 2, y - y % 2, hw + hw % 2, hh + hh % 2)


def detect_hole(template: Path, log: Optional[Callable[[str], None]] = None) -> Tuple[int, int, int, int]:
    """找出模板里的"画中画"矩形（中间那段 16:9 视频位）。

    模板的上半/下半是黑底文字（细节少、亮度低），中间是真实画面（细节多、亮），
    所以按"每 16x16 块的标准差/亮度"分块 → 连通块 → 选纵横比接近 16:9、
    面积最大、离中心最近的那块，就能把整块视频区域完整覆盖。
    """
    lg = log or _log
    tpl = Path(template)
    dur = videoopt.probe_duration(tpl) or 0
    if dur <= 0.5:
        raise TemplateError("模板视频读不出时长：%s" % tpl.name)

    with tempfile.TemporaryDirectory(prefix="tplhole_") as td:
        frame = Path(td) / "f.png"
        if not _grab_frame(tpl, min(dur * 0.2, 3.0), frame):
            return _center_fallback(tpl, lg)
        try:
            from PIL import Image, ImageStat
        except Exception as exc:
            raise TemplateError("缺少 Pillow，无法识别模板画中画位置：%r" % (exc,))

        img = Image.open(frame).convert("L")
        W, H = img.size
        BS = 16
        gw, gh = W // BS, H // BS
        if gw < 4 or gh < 4:
            return _center_fallback(tpl, lg)

        mask = []
        for gy in range(gh):
            row = []
            for gx in range(gw):
                st = ImageStat.Stat(img.crop((gx * BS, gy * BS, (gx + 1) * BS, (gy + 1) * BS)))
                mean, sd = st.mean[0], st.stddev[0]
                row.append(1 if (sd > 14 or mean > 45) else 0)
            mask.append(row)

        seen = [[False] * gw for _ in range(gh)]
        comps = []
        for gy in range(gh):
            for gx in range(gw):
                if seen[gy][gx] or not mask[gy][gx]:
                    continue
                stack = [(gx, gy)]
                seen[gy][gx] = True
                cells = []
                while stack:
                    x, y = stack.pop()
                    cells.append((x, y))
                    for dx in (-1, 0, 1):
                        for dy in (-1, 0, 1):
                            nx, ny = x + dx, y + dy
                            if (0 <= nx < gw and 0 <= ny < gh and not seen[ny][nx]
                                    and mask[ny][nx]):
                                seen[ny][nx] = True
                                stack.append((nx, ny))
                xs = [c[0] for c in cells]
                ys = [c[1] for c in cells]
                x0, x1 = min(xs) * BS, (max(xs) + 1) * BS
                y0, y1 = min(ys) * BS, (max(ys) + 1) * BS
                comps.append((len(cells), x0, y0, x1 - x0, y1 - y0))

        best = None
        cx, cy = W / 2.0, H / 2.0
        for n, x, y, w, h in comps:
            ar = w / float(max(1, h))
            if not (1.45 <= ar <= 2.05):
                continue
            if w < W * 0.5 or h < H * 0.15:      # 中间视频区通常很宽
                continue
            dist = abs((x + w / 2.0) - cx) / (W / 2.0) + abs((y + h / 2.0) - cy) / (H / 2.0)
            if best is None or dist < best[0]:
                best = (dist, x, y, w, h)
        if best:
            _, x, y, w, h = best
            x, y = x - x % 2, y - y % 2
            w = min(W - x, w + w % 2)
            h = min(H - y, h + h % 2)
            lg("模板画中画检测：(%d,%d) %dx%d（模板 %dx%d，%.1fs）"
               % (x, y, w, h, W, H, dur))
            return (x, y, w, h)
        return _center_fallback(tpl, lg)


def compose(template: Path, video: Path, out_path: Path,
            hole: Optional[Tuple[int, int, int, int]] = None,
            keep_template_audio: bool = False,
            template_audio_gain: float = 0.25,
            duration_mode: str = "video",
            log: Optional[Callable[[str], None]] = None) -> Path:
    """把 video 嵌进 template 的画中画位置，输出成片。"""
    lg = log or _log
    tpl = Path(template)
    vid = Path(video)
    out = Path(out_path)
    if not tpl.is_file():
        raise TemplateError("模板不存在：%s" % tpl)
    if not vid.is_file():
        raise TemplateError("视频不存在：%s" % vid)

    tpl_dur = videoopt.probe_duration(tpl)
    if tpl_dur <= 0.5:
        raise TemplateError("模板时长读不出来：%s" % tpl.name)
    vid_dur = videoopt.probe_duration(vid) or tpl_dur
    # 成品时长：默认以豆包成片为准；也可选"以模板为准"
    _mode = str(duration_mode or "video").lower()
    if _mode in ("template", "tpl", "模板"):
        out_dur = tpl_dur
    else:
        out_dur = vid_dur if vid_dur > 0.8 else tpl_dur
    x, y, w, h = hole or detect_hole(tpl, log=lg)
    lg("开始合成：把成片放进模板 %dx%d @ (%d,%d)，模板 %.2f 秒 / 成片 %.2f 秒 → 成品 %.2f 秒"
       % (w, h, x, y, tpl_dur, vid_dur, out_dur))
    lg("成品时长以豆包成片为准：%.2f 秒（模板 %.2f 秒）" % (out_dur, tpl_dur))

    has_v_audio = videoopt.has_audio(vid)
    parts = [
        "[1:v]scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,setsar=1,fps=30[v1]"
        % (w, h, w, h),
        "[0:v][v1]overlay=%d:%d:shortest=0[v]" % (x, y),
    ]
    maps = ["-map", "[v]"]
    if keep_template_audio and has_v_audio:
        parts.append("[0:a]volume=%.2f[a0]" % float(template_audio_gain))
        parts.append("[1:a]atrim=0:%.3f,asetpts=N/SR/TB,volume=1.0,apad[a1]" % vid_dur)
        parts.append("[a0][a1]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]")
        maps += ["-map", "[a]"]
    elif has_v_audio:
        # ★ 只取成片自己的音频，超出部分补静音 —— 绝不循环重复念
        parts.append("[1:a]atrim=0:%.3f,asetpts=N/SR/TB,apad[a]" % vid_dur)
        maps += ["-map", "[a]"]
    else:
        # ★ 模板声音一律不要；成片没声音就补静音轨
        parts.append("anullsrc=channel_layout=stereo:sample_rate=44100[a]")
        maps += ["-map", "[a]"]

    cmd = [_ffmpeg(), "-hide_banner", "-y",
           "-stream_loop", "-1", "-i", str(tpl),
           "-stream_loop", "-1", "-i", str(vid),
           "-filter_complex", ";".join(parts),
           *maps,
           "-t", "%.3f" % out_dur,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-pix_fmt", "yuv420p", "-r", "30",
           "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart",
           str(out)]
    lg("FFmpeg 合成模板中…")
    r = subprocess.run(cmd, capture_output=True, timeout=1800)
    if r.returncode != 0 or not out.is_file() or out.stat().st_size < 10000:
        tail = (r.stderr or b"").decode("utf-8", "replace")[-700:]
        raise TemplateError("模板合成失败：%s" % tail)
    lg("模板合成完成：%s（%.1f MB，%.2f 秒）"
       % (out.name, out.stat().st_size / 1024 / 1024, videoopt.probe_duration(out)))
    return out
