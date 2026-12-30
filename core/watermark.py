# -*- coding: utf-8 -*-
"""
检测视频角落有没有「豆包 AI 生成」水印（**模板匹配**）。

用户要求（2026-10-26）：
  「保存的时候检查一下右下角或者左上角有没有豆包AI生成的标识，
    有的话就不用这个保存的视频，重新保存没有水印的再发布」

为什么不用"边缘占比"那种统计法：
  水印很小（宽约占画面 18%、高只占 2%），任何统计指标都会被画面稀释，
  实测在真实截图上边缘占比只有 0.1% —— 阈值低一点就误判、高一点就漏检。

现在改成模板匹配：
  · 模板 core/wm_template.png 是从用户截图里抠出来的真实「豆包AI生成」笔画
  · 每帧缩到宽 480，只在下边一条（右下）/ 上边一条（左上）里滑动匹配
  · 模板按"画面宽度的 18%"缩放（±15% 容差）
  · 二值边缘图的余弦相似度打分，超过阈值就判"有水印"
"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

TEMPLATES = [Path(__file__).with_name("wm_template.png"),
             Path(__file__).with_name("wm_template_ai.png")]
TEMPLATE = TEMPLATES[0]        # 兼容旧代码

TPL_W_RATIO = 0.18                  # 模板宽度占画面宽度的比例（实测 45/245）
# 每个模板自己的宽度比例（占画面宽）与缩放容差
TPL_RATIOS = [
    (0.18, (0.85, 1.0, 1.15)),   # 旧模板：小「豆包AI生成」
    (0.25, (0.85, 1.0, 1.15)),   # 新模板：右下「AI 生成」，实测约 25%
]
TPL_SCALES = (0.85, 1.0, 1.15)      # 兼容旧代码
SCORE_HIT = 0.45                    # 阈值（实测：真水印 0.63 / 无水印 0.33）
GREY = 0.36                         # 灰区：接近阈值时多打一行日志，便于调参

# 搜索条带（画面比例）：下边一条 / 上边一条
BANDS = {
    "右下": (0.68, 0.90, 1.00, 1.00),
    "左下": (0.00, 0.90, 0.32, 1.00),
    "右上": (0.68, 0.00, 1.00, 0.10),
    "左上": (0.00, 0.00, 0.32, 0.10),
}


# ────────────────────────── 抽帧 ──────────────────────────
def _ffmpeg() -> str:
    from core import videoopt

    return str(videoopt.ffmpeg_exe())


def _run(args: List[str], timeout: int = 60):
    from core import videoopt

    return videoopt._run_hidden(args, timeout=timeout)


def extract_frames(video: Path,
                   ratios: Tuple[float, ...] = (0.2, 0.5, 0.8)) -> List[Path]:
    from core import videoopt

    try:
        dur = videoopt.probe_duration(Path(video))
    except Exception:
        dur = 0
    if not dur or dur <= 0:
        return []
    tmp = Path(tempfile.mkdtemp(prefix="wmchk_"))
    out: List[Path] = []
    for i, r in enumerate(ratios):
        t = max(0.0, min(dur - 0.1, dur * r))
        p = tmp / ("f%d.png" % i)
        try:
            _run([_ffmpeg(), "-hide_banner", "-y", "-ss", "%.3f" % t,
                  "-i", str(video), "-frames:v", "1", "-an", str(p)], timeout=60)
            if p.is_file() and p.stat().st_size > 0:
                out.append(p)
        except Exception:
            continue
    return out


# ────────────────────────── 模板匹配 ──────────────────────────
def _edge_bits(img, thr: int = 8) -> List[List[int]]:
    """把图变成 0/1 掩膜：比局部中值亮 = 1（字是亮的）。"""
    from PIL import ImageFilter

    med = img.filter(ImageFilter.MedianFilter(5))
    a, b = img.load(), med.load()
    w, h = img.size
    return [[1 if (int(a[x, y]) - int(b[x, y])) > thr else 0
             for x in range(w)] for y in range(h)]


_T_CACHE: Dict[Tuple[int, int], Tuple[List[List[int]], int, int]] = {}


def _tpl(width: int, idx: int = 0) -> Tuple[List[List[int]], int, int]:
    key = (idx, width)
    if key in _T_CACHE:
        return _T_CACHE[key]
    from PIL import Image

    t = Image.open(TEMPLATES[idx]).convert("L")
    th = max(6, int(t.height * width / t.width))
    t = t.resize((max(8, width), th), Image.BILINEAR)
    px = t.load()
    bits = [[1 if px[x, y] > 96 else 0 for x in range(t.width)]
            for y in range(t.height)]
    _T_CACHE[key] = (bits, t.width, t.height)
    return _T_CACHE[key]


def _score_at(band: List[List[int]], tpl: List[List[int]],
              ox: int, oy: int, tw: int, th: int) -> float:
    inter = ts = bs = 0
    for y in range(th):
        row_b = band[oy + y]
        row_t = tpl[y]
        for x in range(tw):
            tv = row_t[x]
            bv = row_b[ox + x]
            ts += tv
            bs += bv
            if tv and bv:
                inter += 1
    if not ts or not bs:
        return 0.0
    return inter / ((ts * bs) ** 0.5)


def match_frame(img) -> Dict[str, Any]:
    """在一帧里找水印。返回 {"hit","band","score"}"""
    w, h = img.size
    best = {"hit": False, "band": "", "score": 0.0}
    for name, (x0, y0, x1, y1) in BANDS.items():
        bx, by = int(w * x0), int(h * y0)
        bw = max(16, int(w * (x1 - x0)))
        bh = max(10, int(h * (y1 - y0)))
        if bx + bw > w:
            bw = w - bx
        if by + bh > h:
            bh = h - by
        band = _edge_bits(img.crop((bx, by, bx + bw, by + bh)))
        for _ti in range(len(TEMPLATES)):
            _ratio, _scales = (TPL_RATIOS[_ti] if _ti < len(TPL_RATIOS)
                               else (TPL_W_RATIO, TPL_SCALES))
            for sc in _scales:
                tw = max(10, int(w * _ratio * sc))
                tpl, ttw, tth = _tpl(tw, _ti)
                if ttw > bw or tth > bh:
                    continue
                for oy in range(0, bh - tth + 1, 2):
                    for ox in range(0, bw - ttw + 1, 2):
                        s = _score_at(band, tpl, ox, oy, ttw, tth)
                        if s > best["score"]:
                            best = {"hit": s >= SCORE_HIT, "band": name,
                                    "score": round(s, 3), "tpl": _ti}
    return best


def check_image(path: Path) -> Dict[str, Any]:
    """单张图也支持（调试/自检用）。"""
    from PIL import Image

    im = Image.open(path).convert("L")
    if im.width > 480:
        nh = max(1, int(im.height * 480 / im.width))
        im = im.resize((480, nh), Image.BILINEAR)
    return match_frame(im)


def has_doubao_watermark(video: Path, log=None) -> Dict[str, Any]:
    """
    检查视频角上有没有「豆包AI生成」水印。

    返回 {"ok":bool,"has_watermark":bool,"score":float,"band":str}
    ok=False 表示检查本身没做成（抽帧失败等）。
    """
    lg = log or (lambda m: None)
    try:
        frames = extract_frames(Path(video))
        if not frames:
            lg("  （水印检查跳过：抽帧失败）")
            return {"ok": False, "has_watermark": False,
                    "score": 0.0, "band": ""}
        from PIL import Image

        best = {"hit": False, "band": "", "score": 0.0}
        for f in frames:
            try:
                im = Image.open(f).convert("L")
                if im.width > 480:
                    nh = max(1, int(im.height * 480 / im.width))
                    im = im.resize((480, nh), Image.BILINEAR)
            except Exception:
                continue
            r = match_frame(im)
            if r["score"] > best["score"]:
                best = r
            if r["hit"]:
                best = r
                break
        for f in frames:
            try:
                f.unlink()
            except Exception:
                pass
        try:
            frames[0].parent.rmdir()
        except Exception:
            pass

        if best["hit"]:
            lg("  ⚠ 水印检查命中：%s 角，相似度 %.2f（阈值 %.2f）"
               % (best["band"], best["score"], SCORE_HIT))
        elif best["score"] >= GREY:
            lg("  ⚠ 相似度 %.2f 接近阈值 %.2f（%s 角）—— 这次算通过；"
               "如果作品还带角标，把这行发我"
               % (best["score"], SCORE_HIT, best["band"] or "?"))
        else:
            lg("  ✅ 水印检查通过（最高相似度 %.2f < %.2f）"
               % (best["score"], SCORE_HIT))
        return {"ok": True, "has_watermark": bool(best["hit"]),
                "score": best["score"], "band": best["band"]}
    except Exception as exc:
        lg("  （水印检查出错：%s）" % str(exc)[:70])
        return {"ok": False, "has_watermark": False, "score": 0.0, "band": ""}
