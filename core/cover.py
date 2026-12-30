# -*- coding: utf-8 -*-
"""
第 3 项：封面自动设置 —— 从视频里抽帧做候选，自动挑选最清晰的一张。

为什么重要：抖音发文助手一直在警告「横/竖封面缺失，为增加作品的流量，
建议同时设置横版和竖版封面」。以前项目**从来不管封面**，全靠抖音自己抽帧，
经常抽到模糊帧或黑帧，直接影响播放量。

做法：
  1. ffmpeg 均匀抽 N 帧（默认 7 张，避开片头片尾）
  2. 给每一帧打分：清晰度（拉普拉斯方差）+ 亮度适中 + 信息量
  3. 返回候选列表（含打分），挑分最高的作为推荐
  4. 用户可以在界面上点选任意一张，也可以用 --ai 让打分器挑

说明：这里的"智能挑选"是**本地图像评分**（不联网、不花钱、每次结果一致），
不是调用大模型。比让模型"看图"更稳，也不依赖有没有配 Key。
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

# 抽帧默认参数
DEFAULT_FRAMES = 7          # 用户要求 5~9 张候选
MIN_FRAMES = 5
MAX_FRAMES = 9
# 片头片尾各跳过 4%，避免黑场/字幕板
SKIP_HEAD = 0.04
SKIP_TAIL = 0.04


def _ffmpeg() -> str:
    from core.video_gen import find_ffmpeg

    exe = find_ffmpeg()
    if not exe:
        raise RuntimeError("没找到 ffmpeg。请先在界面上点「安装 ffmpeg」，或让它自动下载。")
    return exe


def _probe_duration(video: Path) -> float:
    """取视频时长（秒）。用 ffprobe，没有就退回 ffmpeg -i 解析。"""
    exe = _ffmpeg()
    probe = str(Path(exe).with_name("ffprobe.exe" if exe.lower().endswith(".exe") else "ffprobe"))
    if Path(probe).is_file():
        try:
            out = subprocess.run(
                [probe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=nw=1:nk=1", str(video)],
                capture_output=True, text=True, timeout=60)
            return float((out.stdout or "0").strip() or 0)
        except Exception:
            pass
    try:
        out = subprocess.run([exe, "-i", str(video)], capture_output=True, text=True, timeout=60)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", out.stderr or "")
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 0.0


def extract_frames(video: Path, count: int = DEFAULT_FRAMES,
                   out_dir: Optional[Path] = None,
                   width: int = 720) -> List[Dict[str, Any]]:
    """
    均匀抽 count 帧（跳过片头片尾），返回 [{path, at, index}]。

    每帧单独一次 ffmpeg 调用（-ss 定位 + 取一帧），这样能精确控制时间点；
    一次抽多张的 fps 滤镜不好精确避开头尾。
    """
    video = Path(video)
    if not video.is_file():
        raise RuntimeError("视频文件不存在：%s" % video)
    count = max(MIN_FRAMES, min(MAX_FRAMES, int(count or DEFAULT_FRAMES)))

    duration = _probe_duration(video)
    if duration <= 0.5:
        raise RuntimeError("读不出视频时长（文件可能损坏，或 ffmpeg 没装好）")

    out_dir = out_dir or (config.TMP_DIR / ("cover_%s" % video.stem[:24]))
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.jpg"):
        try:
            old.unlink()
        except Exception:
            pass

    start = duration * SKIP_HEAD
    end = duration * (1 - SKIP_TAIL)
    span = max(0.1, end - start)
    frames: List[Dict[str, Any]] = []
    exe = _ffmpeg()

    for i in range(count):
        at = start + span * (i / max(1, count - 1))
        target = out_dir / ("frame_%02d.jpg" % (i + 1))
        cmd = [exe, "-y", "-ss", "%.3f" % at, "-i", str(video),
               "-frames:v", "1", "-q:v", "3",
               "-vf", "scale=%d:-2" % width, str(target)]
        try:
            subprocess.run(cmd, capture_output=True, timeout=90)
        except Exception:
            continue
        if target.is_file() and target.stat().st_size > 1024:
            frames.append({"index": i + 1, "path": str(target), "at": round(at, 2)})
    if not frames:
        raise RuntimeError("抽帧失败（ffmpeg 没输出图片）。把这条发我：%s" % " ".join(cmd[:6]))
    return frames


# --------------------------------------------------------------------------
# 打分
# --------------------------------------------------------------------------
def score_frame(path: Path) -> Dict[str, Any]:
    """
    给一帧打分。分数越高越适合当封面。

    三个维度（都归一化到 0~100）：
      sharp  清晰度：拉普拉斯（边缘）响应的方差 —— 糊的帧方差很小
      bright 亮度：太暗/太亮的都扣分，中间调最好
      color  色彩丰富度：灰度标准差太小 = 纯色/黑屏
    """
    try:
        from PIL import Image, ImageFilter, ImageStat
    except Exception:
        return {"score": 0, "note": "没有 PIL，无法评分"}

    try:
        img = Image.open(path).convert("L")
        img.thumbnail((480, 480))
        # 清晰度：找边缘后看方差
        edges = img.filter(ImageFilter.FIND_EDGES)
        st = ImageStat.Stat(edges)
        sharp_raw = st.var[0] if st.var else 0.0
        # 亮度
        full = ImageStat.Stat(img)
        mean = full.mean[0] if full.mean else 0.0
        stddev = full.stddev[0] if full.stddev else 0.0
    except Exception as exc:
        return {"score": 0, "note": "读图失败：%s" % exc}

    # 清晰度：经验区间，800 以上算很清晰
    sharp = max(0.0, min(100.0, math.log10(sharp_raw + 1) / math.log10(3000) * 100))
    # 亮度：理想 110~150（0~255）
    bright = max(0.0, 100.0 - abs(mean - 128) / 128 * 140)
    # 层次：标准差 40~80 比较有内容
    color = max(0.0, min(100.0, stddev / 80 * 100))

    total = sharp * 0.55 + bright * 0.25 + color * 0.20
    return {
        "score": round(total, 1),
        "sharp": round(sharp, 1),
        "bright": round(bright, 1),
        "color": round(color, 1),
        "mean": round(mean, 1),
        "note": "清晰度 %.0f / 亮度 %.0f / 层次 %.0f" % (sharp, bright, color),
    }


def pick_best(frames: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    best = None
    for f in frames:
        s = score_frame(Path(f["path"]))
        f.update(s)
        if best is None or f["score"] > best["score"]:
            best = f
    return best


def candidates(video: Path, count: int = DEFAULT_FRAMES,
               out_dir: Optional[Path] = None) -> Dict[str, Any]:
    """
    抽帧 + 打分，返回 {ok, video, frames:[{index,at,path,file,score,...}], best_index}

    file 字段是**文件名**，界面直接拼 /uploads 或专用路由显示。
    """
    frames = extract_frames(video, count=count, out_dir=out_dir)
    best = pick_best(frames)
    for f in frames:
        f["file"] = Path(f["path"]).name
    return {
        "ok": True,
        "video": str(video),
        "count": len(frames),
        "frames": frames,
        "best_index": (best or {}).get("index"),
        "best_file": (best or {}).get("file"),
    }


async def candidates_async(video: Path, count: int = DEFAULT_FRAMES) -> Dict[str, Any]:
    """异步包装：抽帧是 CPU/IO 活，别堵住事件循环。"""
    return await asyncio.to_thread(candidates, video, count)
