# -*- coding: utf-8 -*-
"""
图片尺寸工具。

为什么需要：
百应商品图挂在 CDN 上，页面里 <img> 用的往往是**缩略图**地址
（带 ~c5_300x300.jpg / ?x-oss-process=image/resize,w_300 这类后缀），
边长可能只有 300 像素。而 Agnes 明确要求边长在 256~5760 之间，
直接拿缩略图去生成视频会被拒。

所以这里做三件事：
  1) 读图片真实尺寸（纯 Python 解析文件头，不依赖 Pillow）
  2) 把 CDN 缩略图地址改写成大图地址
  3) 实在太小就用 ffmpeg 放大到够用
"""

from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Optional, Tuple

# Agnes 的要求：边长 256 ~ 5760
MIN_SIDE = 256
MAX_SIDE = 5760
# 我们主动放大到这个尺寸，够清晰又不会超限
TARGET_SIDE = 1080


# --------------------------------------------------------------------------
# 读尺寸（纯 Python，不装 Pillow 也能用）
# --------------------------------------------------------------------------
def image_size(path) -> Optional[Tuple[int, int]]:
    """返回 (宽, 高)，读不出来返回 None。"""
    try:
        with open(path, "rb") as fh:
            head = fh.read(32)
            if len(head) < 12:
                return None

            # PNG
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                w, h = struct.unpack(">II", head[16:24])
                return int(w), int(h)

            # GIF
            if head[:6] in (b"GIF87a", b"GIF89a"):
                w, h = struct.unpack("<HH", head[6:10])
                return int(w), int(h)

            # BMP
            if head[:2] == b"BM":
                w, h = struct.unpack("<ii", head[18:26])
                return abs(int(w)), abs(int(h))

            # WEBP
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                fmt = head[12:16]
                if fmt == b"VP8 ":
                    w = struct.unpack("<H", head[26:28])[0] & 0x3FFF
                    h = struct.unpack("<H", head[28:30])[0] & 0x3FFF
                    return int(w), int(h)
                if fmt == b"VP8L":
                    bits = struct.unpack("<I", head[21:25])[0]
                    return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
                if fmt == b"VP8X":
                    w = int.from_bytes(head[24:27], "little") + 1
                    h = int.from_bytes(head[27:30], "little") + 1
                    return w, h

            # JPEG：扫 SOF 段
            if head[:2] == b"\xff\xd8":
                fh.seek(2)
                while True:
                    marker = fh.read(2)
                    if len(marker) < 2 or marker[0] != 0xFF:
                        return None
                    code = marker[1]
                    if code in (0xD8, 0xD9) or 0xD0 <= code <= 0xD7:
                        continue
                    size_raw = fh.read(2)
                    if len(size_raw) < 2:
                        return None
                    seg_len = struct.unpack(">H", size_raw)[0]
                    if code in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                                0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                        data = fh.read(5)
                        if len(data) < 5:
                            return None
                        h, w = struct.unpack(">HH", data[1:5])
                        return int(w), int(h)
                    fh.seek(seg_len - 2, 1)
    except Exception:
        return None
    return None


def size_text(path) -> str:
    wh = image_size(path)
    if not wh:
        return "尺寸未知"
    return "%d×%d" % wh


def is_big_enough(path, min_side: int = MIN_SIDE) -> bool:
    wh = image_size(path)
    if not wh:
        return True          # 读不出来就不拦，交给供应商自己判断
    return min(wh) >= min_side


# --------------------------------------------------------------------------
# CDN 缩略图 → 大图
# --------------------------------------------------------------------------
# ~c5_300x300.jpg / ~c5_300x300.webp / ~c5_300x300.jpeg
_SUFFIX_C5 = re.compile(r"~(c\d+_)(\d{2,4})x(\d{2,4})(\.\w{3,4})(.*)$")
# ~tplv-xxxx-c5:300:300.jpeg
_TPL_C5 = re.compile(r"(-c\d+):(\d{2,4}):(\d{2,4})(\.\w{3,4})")
# 常见的 _300x300 / @300w_300h / -300x300 后缀
_PLAIN_SIZE = re.compile(r"([_@-])(\d{2,4})[xX_](\d{2,4})(?=\.\w{3,4}|$)")
# ?x-oss-process=image/resize,w_300 之类
_OSS_RESIZE = re.compile(r"([?&])x-oss-process=[^&]*", re.I)
# ?w=300&h=300 之类
_WH_QUERY = re.compile(r"([?&])(w|h|width|height|size)=\d+", re.I)


def bigger_image_url(url: str, side: int = TARGET_SIDE) -> str:
    """
    把 CDN 缩略图地址改写成大图地址（尽力而为，改不动就原样返回）。

    覆盖抖音/字节常见的几种 CDN 写法。
    """
    if not url:
        return url
    out = url

    # 1) ~c5_300x300.jpg → ~c5_1080x1080.jpg
    def _c5(m):
        return "~%s%dx%d%s%s" % (m.group(1), side, side, m.group(4), m.group(5))

    out = _SUFFIX_C5.sub(_c5, out)

    # 2) ~tplv-xxx-c5:300:300.jpeg → ~tplv-xxx-c5:1080:1080.jpeg
    def _tpl(m):
        return "%s:%d:%d%s" % (m.group(1), side, side, m.group(4))

    out = _TPL_C5.sub(_tpl, out)

    # 3) 去掉 OSS / 查询串里的缩放参数（去掉就是原图）
    out = _OSS_RESIZE.sub(r"\1", out)
    out = _WH_QUERY.sub(r"\1", out)
    out = re.sub(r"[?&]+$", "", out)
    out = out.replace("?&", "?").replace("&&", "&")

    # 4) 普通 _300x300 后缀 → _1080x1080
    if out == url:
        def _plain(m):
            return "%s%dx%d" % (m.group(1), side, side)

        out = _PLAIN_SIZE.sub(_plain, out)

    return out


def candidate_urls(url: str, side: int = TARGET_SIDE) -> list:
    """返回值得尝试的图片地址列表（大图优先，原图兜底）。"""
    big = bigger_image_url(url, side)
    out = []
    for u in (big, url):
        if u and u not in out:
            out.append(u)
    return out


# --------------------------------------------------------------------------
# 太小就用 ffmpeg 放大
# --------------------------------------------------------------------------
def upscale(path, side: int = TARGET_SIDE, ffmpeg: Optional[str] = None) -> bool:
    """把图片放大到至少 side 边长。成功返回 True（原地覆盖）。"""
    import subprocess

    wh = image_size(path)
    if not wh or min(wh) >= side:
        return bool(wh)
    if not ffmpeg:
        return False

    src = Path(path)
    tmp = src.with_name(src.stem + "__big" + src.suffix)
    # 短边放大到 side，长边等比（-2 保证是偶数）。用 iw/ih 判断横竖，别用 a（不可靠）
    vf = ("scale=w='if(gt(iw,ih),-2,%d)':h='if(gt(iw,ih),%d,-2)':flags=lanczos"
          % (side, side))
    try:
        proc = subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(src), "-vf", vf, str(tmp)],
            capture_output=True, timeout=120,
        )
        if proc.returncode != 0 or not tmp.is_file():
            err = (proc.stderr or b"").decode("utf-8", "ignore").strip()[:200]
            if err:
                print("[imgutil.upscale] ffmpeg 报错: %s" % err)
            tmp.unlink(missing_ok=True)
            return False
        tmp.replace(src)
        return True
    except Exception as exc:
        print("[imgutil.upscale] 异常: %s" % exc)
        tmp.unlink(missing_ok=True)
        return False
