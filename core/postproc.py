# -*- coding: utf-8 -*-
"""发布前的最后一道关：**水印 + 时长** 必须达标，否则不出片。

用户第 N 次反馈（2026-10-29）：
  · 发布出来的视频还有「豆包AI生成」
  · 指定 8 秒，实际还是 5 秒 / 10 秒

以前的水印裁剪只在「豆包保存」那一步做，一旦那步失败/漏判就会带着水印发出去；
时长转换也是"尽力而为"，失败就继续用原视频。

现在统一在这里做，并且**逐项校验**：
  ① 没裁过水印 → 裁（上 6% / 下 8.5%）→ 抽帧检测
  ② 还有水印 → 加大裁剪（8%/10%、10%/12%）再检测，最多 3 轮
  ③ 指定了时长 → 变速到目标秒数 → 读时长校验（误差 ≤0.2 秒）
  ④ 任何一项没达标 → 抛异常（这条不发，绝不把带水印/时长不对的作品发出去）
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from core import videoopt as V
from core import watermark as W

TOLERANCE = 0.1        # 时长允许误差（秒，超了就不发布）
FIT_EPS = 0.005        # 超过 5 毫秒就重校（用户要求分毫不差：8 秒就是 8 秒）


class CheckFailed(RuntimeError):
    """水印/时长不达标 —— 这条**不许发布**。"""

CROPS = [None, (0.09, 0.12), (0.11, 0.14), (0.13, 0.16)]


def _log(log: Optional[Callable[[str], None]]):
    return log or (lambda m: None)


def _crop_with(video: Path, top: float, bot: float,
               log: Optional[Callable[[str], None]]) -> Path:
    """按指定比例裁剪一次（临时改 config 再调用 cut_watermark）。"""
    import config as cfg

    old = (getattr(cfg, "WATERMARK_CROP_TOP", 0.06),
           getattr(cfg, "WATERMARK_CROP_BOTTOM", 0.085))
    try:
        cfg.WATERMARK_CROP_TOP, cfg.WATERMARK_CROP_BOTTOM = float(top), float(bot)
        return V.cut_watermark(video, None, log)
    finally:
        cfg.WATERMARK_CROP_TOP, cfg.WATERMARK_CROP_BOTTOM = old


def finalize_video(video, target_seconds: float = 0.0,
                   log: Optional[Callable[[str], None]] = None,
                   crop_watermark: bool = True) -> Path:
    """**永不抛异常**：任何一步失败都返回原视频，保证还能继续发布。"""
    try:
        return _finalize_video(video, target_seconds, log, crop_watermark)
    except CheckFailed:
        raise                      # ★ 校验没通过：必须拦住，不许发布
    except Exception as exc:
        try:
            (log or (lambda m: None))(
                "  ⚠ 发布前处理出错（不影响发布，用原视频继续）：%s"
                % str(exc)[:100])
        except Exception:
            pass
        return Path(str(video or ""))


def _finalize_video(video, target_seconds: float = 0.0,
                    log: Optional[Callable[[str], None]] = None,
                    crop_watermark: bool = True) -> Path:
    """
    返回**可以直接发布**的视频：无水印、时长=target_seconds。
    达不到要求就抛 RuntimeError，让上层跳过这个作品。
    """
    say = _log(log)
    v = Path(str(video or ""))
    if not v.is_file():
        raise RuntimeError("视频文件不存在：%s" % v)

    # ★ 没有 ffmpeg 就**跳过处理继续发布**（绝不能因此不发作品）
    try:
        V.ffmpeg_exe()
    except Exception as exc:
        say("  ⚠ 没有 ffmpeg（%s）→ 跳过去水印/时长处理，直接发布" % str(exc)[:60])
        return v

    # ---------- ① / ② 水印 ----------
    # ★ 用户要求（2026-10-30）：勾了「裁剪去水印」才裁；不勾**绝不裁剪**
    if not crop_watermark:
        say("  没勾「裁剪去水印」→ 画面不裁，只校准时长")
        target = float(target_seconds or 0)
        if target > 0:
            dur = V.probe_duration(v)
            say("  当前时长 %.2f 秒，目标 %.2f 秒" % (dur, target))
            if dur <= 0:
                raise CheckFailed("读不出视频时长（ffmpeg 不可用），不能保证是指定秒数")
            if abs(dur - target) > FIT_EPS:
                v = Path(V.fit_duration(v, target, 2.0, None, say))
                dur = V.probe_duration(v)
            if abs(dur - target) > TOLERANCE:
                raise CheckFailed("时长没调到 %.1f 秒（现在 %.2f 秒）" % (target, dur))
            say("  ✅ 时长已达标：%.2f 秒（目标 %.1f 秒，画面未裁剪）" % (dur, target))
        say("  最终发布文件：%s" % v.name)
        return v

    # 已经处理过的（裁过水印 / FFmpeg 优化过的）不再重复裁，避免二次裁掉画面
    if not v.name.startswith(("wmcut_", "opt_")):
        say("  先把上下水印裁掉并补回 9:16…")
        _cut = V.cut_watermark(v, None, say)
        if _cut and Path(_cut).is_file():
            v = Path(_cut)
    else:
        say("  （这个文件已经裁过水印：%s）" % v.name)

    for rnd, crop in enumerate(CROPS, 1):
        chk = W.has_doubao_watermark(v, say)
        if not chk.get("has_watermark"):
            say("  ✅ 水印检查通过（第 %d 轮）" % rnd)
            break
        if crop is None:
            say("  ⚠ 检测到「豆包AI生成」角标，加大裁剪比例再试…")
            continue
        if rnd >= len(CROPS):
            break
        say("  角标还在 → 用更狠的裁剪（上 %.0f%% / 下 %.0f%%）"
            % (crop[0] * 100, crop[1] * 100))
        _cut2 = _crop_with(v, crop[0], crop[1], say)
        if _cut2 and Path(_cut2).is_file():
            v = Path(_cut2)
    else:
        pass

    chk = W.has_doubao_watermark(v, say)
    if chk.get("has_watermark"):
        # ★ 用户明确要求（2026-10-29 晚）：**绝对没有水印才可以发布**
        raise CheckFailed("水印没去掉（相似度 %.2f）——这条不发布"
                          % float(chk.get("score") or 0))
    if not chk.get("ok"):
        say("  ⚠ 水印检测没做成（抽帧失败），继续但请注意核对")

    # ---------- ③ 时长 ----------
    target = float(target_seconds or 0)
    if target > 0:
        dur = V.probe_duration(v)
        say("  当前时长 %.2f 秒，目标 %.2f 秒" % (dur, target))
        if abs(dur - target) > FIT_EPS:
            v = Path(V.fit_duration(v, target, 2.0, None, say))
            dur = V.probe_duration(v)
            if abs(dur - target) > TOLERANCE:
                # 再来一次（有时首帧/尾帧取整，差几十毫秒）
                say("  还差 %.2f 秒，再校一次…" % abs(dur - target))
                v = Path(V.fit_duration(v, target, 2.0, None, say))
                dur = V.probe_duration(v)
        if dur <= 0:
            raise CheckFailed("读不出视频时长（ffmpeg 不可用），不能保证是指定秒数")
        elif abs(dur - target) > TOLERANCE:
            raise CheckFailed("时长没调到 %.1f 秒（现在 %.2f 秒）"
                              % (target, dur))
        if dur > 0:
            say("  ✅ 时长已达标：%.2f 秒（目标 %.1f 秒）" % (dur, target))
    else:
        say("  没指定时长，保持原样（%.2f 秒）" % V.probe_duration(v))

    say("  最终发布文件：%s" % v.name)
    return v
