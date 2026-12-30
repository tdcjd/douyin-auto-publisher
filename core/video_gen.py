# -*- coding: utf-8 -*-
"""
AI 视频生成 —— 用提示词 / 图片生成 5、10、15 秒短视频。

支持的供应商（base_url 都可配置，方便走代理或用兼容服务）：

  * ark       火山方舟 · 豆包 Seedance
              本地图片可以直接用（自动转 base64），质量好、支持首尾帧
  * dashscope 阿里云百炼 · 通义万相
              图片需要公网 URL（给本地图片会明确报错并说明原因）

关于 15 秒：
  各家 API 单次一般只支持 5 秒或 10 秒，所以超长的部分会**自动切成多段**生成，
  再用尾帧串接（火山方舟支持 return_last_frame）保持画面连续，最后用 ffmpeg 拼起来。
  没有 ffmpeg 时会明确告诉你怎么办，而不是默默失败。

生成的视频统一落到 data/uploads/，所以**生成完就能直接走现有的发布流程发抖音**。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence
from urllib.parse import quote

import config
from core import store


class VideoGenError(Exception):
    """可以直接展示给用户的错误。"""


class GenCancelled(Exception):
    """用户点了停止。"""


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def _http_json(
    url: str,
    payload: Optional[dict] = None,
    method: str = "POST",
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 60,
) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:600]
        except Exception:
            pass
        raise VideoGenError("接口返回 HTTP %s：%s" % (exc.code, detail)) from None
    except urllib.error.URLError as exc:
        raise VideoGenError("连不上接口：%s" % exc.reason) from None


async def _http_json_async(*args, **kwargs) -> dict:
    """把阻塞的 urllib 丢到线程里，不卡住 asyncio 事件循环。"""
    return await asyncio.to_thread(_http_json, *args, **kwargs)


def _deep_find(data: Any, keys: Sequence[str]) -> Any:
    """在任意层级的 JSON 里递归找第一个匹配 key 的值。"""
    keyset = {k.lower() for k in keys}
    stack = [data]
    while stack:
        cur = stack.pop(0)
        if isinstance(cur, dict):
            for k, v in cur.items():
                if k.lower() in keyset and v not in (None, "", [], {}):
                    return v
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return None


_STATUS_OK = {"succeeded", "success", "succeed", "completed", "complete", "finished", "done"}
_STATUS_BAD = {"failed", "fail", "error", "expired", "canceled", "cancelled"}
_STATUS_RUN = {"running", "processing", "in_progress", "generating"}
_STATUS_WAIT = {"queued", "pending", "submitted", "waiting", "created"}


def _normalize_status(raw: str) -> str:
    s = (raw or "").strip().lower()
    if s in _STATUS_OK:
        return "succeeded"
    if s in _STATUS_BAD:
        return "failed"
    if s in _STATUS_RUN:
        return "running"
    if s in _STATUS_WAIT:
        return "queued"
    return "running"


def _image_ref(path_or_url: str) -> str:
    """把本地图片转成 base64 data URL；已经是 URL 就原样返回。"""
    value = (path_or_url or "").strip()
    if not value:
        return ""
    if value.startswith(("http://", "https://", "data:")):
        return value
    p = Path(value)
    if not p.is_file():
        raise VideoGenError("找不到图片文件：%s" % value)
    ext = p.suffix.lower().lstrip(".")
    mime = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "webp": "webp",
            "bmp": "bmp", "gif": "gif", "tif": "tiff", "tiff": "tiff"}.get(ext, "jpeg")
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return "data:image/%s;base64,%s" % (mime, b64)


def _download(url: str, dest: Path, headers: Optional[Dict[str, str]] = None) -> Path:
    """下载生成的视频。先不带鉴权试一次，401/403 再带 key 重试。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    attempts = [None]
    if headers and "Authorization" in headers:
        attempts.append(headers)
    last: Optional[Exception] = None
    for hdrs in attempts:
        try:
            req = urllib.request.Request(url, method="GET")
            for k, v in (hdrs or {}).items():
                req.add_header(k, v)
            with urllib.request.urlopen(req, timeout=300) as resp, open(dest, "wb") as fh:
                shutil.copyfileobj(resp, fh)
            if dest.stat().st_size > 1024:
                return dest
            last = VideoGenError("下载到的文件太小，可能不是视频")
        except Exception as exc:
            last = exc
            continue
    raise VideoGenError("下载生成结果失败：%s" % last)


# --------------------------------------------------------------------------
# ffmpeg（拼接 / 抽帧）
# --------------------------------------------------------------------------
def find_ffmpeg() -> str:
    """找 ffmpeg：先看 PATH，再看 data/bin。"""
    found = shutil.which("ffmpeg")
    if found:
        return found
    direct = config.BIN_DIR / "ffmpeg.exe"
    if direct.is_file():
        return str(direct)
    if config.BIN_DIR.is_dir():
        for p in config.BIN_DIR.rglob("ffmpeg.exe"):
            return str(p)
    return ""


def _download_file(url: str, dest: Path, say: Callable[[str], None], timeout: int = 1800) -> int:
    """带进度回报的下载。"""
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", "Mozilla/5.0")
    total = 0
    got = 0
    next_report = 8 * 1024 * 1024
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as fh:
        try:
            total = int(resp.headers.get("Content-Length") or 0)
        except Exception:
            total = 0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            got += len(chunk)
            if got >= next_report:
                next_report += 8 * 1024 * 1024
                if total:
                    say("已下载 %.1f / %.1f MB（%d%%）" % (got / 1048576, total / 1048576, got * 100 // total))
                else:
                    say("已下载 %.1f MB" % (got / 1048576))
    return got


def download_ffmpeg(log: Optional[Callable[[str], None]] = None) -> str:
    """下载一份免安装的 ffmpeg 到 data/bin（只有要拼 15 秒时才需要）。"""
    say = log or (lambda m: None)
    config.BIN_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = config.BIN_DIR / "ffmpeg-download.zip"
    errors: List[str] = []

    for url in config.FFMPEG_DOWNLOAD_URLS:
        say("正在下载 ffmpeg（约 110MB，用于把多段视频拼成 15 秒）")
        say("来源：%s" % url)
        try:
            zip_path.unlink(missing_ok=True)
            size = _download_file(url, zip_path, say)
            if size < 1024 * 1024:
                raise VideoGenError("下载到的文件太小，可能不是有效的压缩包")
            say("下载完成（%.1f MB），正在解压…" % (size / 1048576))
            break
        except Exception as exc:
            errors.append("%s → %s" % (url, exc))
            say("这个来源失败了，换下一个…")
            zip_path.unlink(missing_ok=True)
            continue
    else:
        raise VideoGenError(
            "所有下载来源都失败了：\n  " + "\n  ".join(errors) +
            "\n\n你可以手动下载 ffmpeg 的 Windows 版，把 ffmpeg.exe 放到这个目录里：\n  %s" % config.BIN_DIR
        )

    try:
        with zipfile.ZipFile(zip_path) as zf:
            target = None
            for name in zf.namelist():
                if name.replace("\\", "/").endswith("bin/ffmpeg.exe"):
                    target = name
                    break
            if target is None:
                raise VideoGenError("下载包里没有找到 ffmpeg.exe")
            with zf.open(target) as src, open(config.BIN_DIR / "ffmpeg.exe", "wb") as dst:
                shutil.copyfileobj(src, dst)
    finally:
        zip_path.unlink(missing_ok=True)

    found = str(config.BIN_DIR / "ffmpeg.exe")
    if not Path(found).is_file():
        raise VideoGenError("解压 ffmpeg 失败")
    say("ffmpeg 已就绪，现在可以生成 15 秒视频了")
    return found


def _run_ffmpeg(args: List[str], timeout: int = 600) -> subprocess.CompletedProcess:
    creation = 0
    if os.name == "nt":
        creation = 0x08000000  # CREATE_NO_WINDOW，避免打包后弹黑框
    return subprocess.run(
        args, capture_output=True, creationflags=creation, timeout=timeout
    )


def concat_videos(parts: Sequence[Path], out_path: Path, log: Optional[Callable[[str], None]] = None) -> Path:
    """把多段视频按顺序拼成一个。优先无损拼接，失败则重新编码。"""
    say = log or (lambda m: None)
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise VideoGenError(
            "要生成 15 秒需要把多段视频拼起来，但没找到 ffmpeg。\n"
            "解决方式二选一：\n"
            "  1) 在「设置 → AI 视频生成」里点「一键下载 ffmpeg」（约 90MB，自动装好）\n"
            "  2) 也可以改成生成 5 秒或 10 秒"
        )

    list_file = out_path.with_suffix(".txt").resolve()
    out_path = out_path.resolve()
    # 清单里的路径必须是绝对的：ffmpeg 会拿它当"相对于清单文件"来解析，用相对路径会找不到
    list_file.write_text(
        "\n".join(
            "file '%s'" % Path(p).resolve().as_posix().replace("'", "'\\''")
            for p in parts
        ),
        encoding="utf-8",
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        say("正在拼接 %d 段视频…" % len(parts))
        res = _run_ffmpeg([
            ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
            "-c", "copy", str(out_path),
        ])
        if res.returncode != 0 or not out_path.is_file() or out_path.stat().st_size < 1024:
            say("无损拼接失败，改用重新编码（会慢一点）…")
            res = _run_ffmpeg([
                ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-c:a", "aac", "-b:a", "128k", str(out_path),
            ], timeout=1800)
        if res.returncode != 0 or not out_path.is_file():
            tail = (res.stderr or b"").decode("utf-8", errors="replace")[-500:]
            raise VideoGenError("拼接失败：%s" % tail)
        return out_path
    finally:
        list_file.unlink(missing_ok=True)


def extract_first_frame(video_path: str, log: Optional[Callable[[str], None]] = None) -> Path:
    """从视频里抽第一帧当首帧图（用于"拿一段视频当素材生成新视频"）。"""
    say = log or (lambda m: None)
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise VideoGenError(
            "用视频当素材需要先抽第一帧，这需要 ffmpeg。\n"
            "可以在「设置 → AI 视频生成」里点「一键下载 ffmpeg」，或者直接改用图片。"
        )
    src = Path(video_path)
    if not src.is_file():
        raise VideoGenError("找不到视频文件：%s" % video_path)
    out = config.GEN_DIR / ("frame_%s.png" % uuid.uuid4().hex[:8])
    say("正在从视频里抽取第一帧…")
    res = _run_ffmpeg([ffmpeg, "-y", "-i", str(src), "-frames:v", "1", str(out)], timeout=300)
    if res.returncode != 0 or not out.is_file():
        tail = (res.stderr or b"").decode("utf-8", errors="replace")[-400:]
        raise VideoGenError("抽帧失败：%s" % tail)
    return out


# --------------------------------------------------------------------------
# 供应商适配
# --------------------------------------------------------------------------
class BaseProvider:
    name = "base"
    label = "base"

    def __init__(self, settings: Dict[str, Any]) -> None:
        self.settings = settings

    @property
    def _meta(self) -> Dict[str, Any]:
        return config.VIDEO_PROVIDERS.get(self.name, {})

    @property
    def max_duration(self) -> int:
        return int(self._meta.get("max_duration", 5))

    @property
    def min_duration(self) -> int:
        return int(self._meta.get("min_duration", 1))

    @property
    def allowed_durations(self) -> Optional[List[int]]:
        return self._meta.get("allowed_durations")

    def api_key(self) -> str:
        field = config.VIDEO_PROVIDERS.get(self.name, {}).get("key_field", "")
        return (self.settings.get(field) or "").strip()

    def headers(self) -> Dict[str, str]:
        return {"Authorization": "Bearer " + self.api_key()}

    async def submit(self, req: Dict[str, Any]) -> str:
        raise NotImplementedError

    async def poll(self, task_id: str) -> Dict[str, Any]:
        raise NotImplementedError

    def parse_status(self, data: dict) -> Dict[str, Any]:
        raw = _deep_find(data, ("status", "task_status", "state")) or ""
        status = _normalize_status(str(raw))
        info: Dict[str, Any] = {"status": status, "raw_status": str(raw)}
        video = _deep_find(data, ("video_url", "url", "video", "output_url", "result_url"))
        if isinstance(video, str) and video.startswith("http"):
            info["video_url"] = video
        last = _deep_find(data, ("last_frame_url", "last_frame", "tail_image_url"))
        if isinstance(last, str) and last.startswith("http"):
            info["last_frame_url"] = last
        msg = _deep_find(data, ("message", "error", "err_msg", "fail_reason"))
        if msg and status == "failed":
            info["message"] = str(msg)[:300]
        return info


class AgnesProvider(BaseProvider):
    """Agnes AI · Agnes Video 2.5（OpenAI Videos 兼容接口）。"""

    name = "agnes"
    label = "Agnes AI · Agnes Video 2.5"

    _SIZE = {
        "480p": "720P", "720p": "720P", "720P": "720P",
        "1080p": "1080P", "1080P": "1080P",
        "1k": "1K", "1K": "1K", "2k": "2K", "2K": "2K",
    }

    def base(self) -> str:
        return (self.settings.get("agnes_base_url") or "https://apihub.agnes-ai.com/v1").rstrip("/")

    def poll_base(self) -> str:
        """查询接口不在 /v1 下面，要去掉。"""
        b = self.base()
        return b[:-3] if b.endswith("/v1") else b

    def model(self) -> str:
        return (self.settings.get("agnes_model") or "agnes-video-2.5").strip()

    async def submit(self, req: Dict[str, Any]) -> str:
        image = req.get("image") or ""
        last_image = req.get("last_image") or ""

        for one in (image, last_image):
            if one and not str(one).startswith(("http://", "https://")):
                raise VideoGenError(
                    "Agnes AI 要求图片是**公网可访问的地址**，不接受本地文件。\n"
                    "三种解决办法：\n"
                    "  1) 用「选品」功能从百应提取商品图 —— 那种图本身就是公网 CDN 地址，最省事\n"
                    "  2) 换成「火山方舟 · 豆包 Seedance」，它支持本地图片直接上传\n"
                    "  3) 自己把图片传到一个图床，把图片链接填进来"
                )

        duration = max(4, min(12, int(req.get("duration") or 5)))   # 官方支持 4~12 秒

        body: Dict[str, Any] = {
            "model": req.get("model") or self.model(),
            "prompt": req["prompt"],
            "seconds": str(duration),
            "size": self._SIZE.get((req.get("resolution") or "720p"), "720P"),
            "aspect_ratio": req.get("ratio") or "16:9",
        }
        if image:
            body["mode"] = "keyframe"
            body["first_frame"] = _image_ref(image)
            if last_image:
                body["last_frame"] = _image_ref(last_image)
        else:
            body["mode"] = "text"
        if req.get("seed"):
            try:
                body["seed"] = int(req["seed"])
            except Exception:
                pass

        data = await _http_json_async(
            self.base() + "/videos", body, "POST", self.headers(), timeout=120
        )
        video_id = _deep_find(data, ("video_id", "id", "task_id"))
        if not video_id:
            raise VideoGenError("Agnes 没有返回任务 id：%s" % json.dumps(data, ensure_ascii=False)[:300])
        return str(video_id)

    async def poll(self, task_id: str) -> Dict[str, Any]:
        url = "%s/agnesapi?video_id=%s&model_name=%s" % (
            self.poll_base(), quote(str(task_id)), quote(self.model())
        )
        data = await _http_json_async(url, None, "GET", self.headers(), timeout=60)
        info = self.parse_status(data)
        err = data.get("error")
        if isinstance(err, dict) and err.get("message"):
            info["message"] = str(err["message"])[:300]
        elif isinstance(err, str) and err:
            info["message"] = err[:300]
        return info


class ArkProvider(BaseProvider):
    """火山方舟 · 豆包 Seedance。

    默认用 **Seedance 1.5 Pro**（doubao-seedance-1-5-pro-251215）：
      * 一个模型同时支持文生视频和图生视频（旧版要分两个模型 ID）
      * 单段 4~12 秒（比旧版的 5/10 灵活，15 秒可以切成 8+7）
      * 支持 generate_audio 生成音频
      * 支持 return_last_frame 直接拿尾帧串接下一段

    旧的 doubao-seedance-1-0-lite-i2v-250428 / -250528 已在逐步下线，
    所以这里不再作为默认值。想用别的模型可以在设置里改「模型名」。
    """

    name = "ark"
    label = "火山方舟 · 豆包 Seedance 1.5 Pro"
    # 当前有效的模型 ID（2026 年）
    MODEL_15_PRO = "doubao-seedance-1-5-pro-251215"
    MODEL_PRO = "doubao-seedance-1-0-pro-250428"
    MODEL_PRO_FAST = "doubao-seedance-1-0-pro-fast-250528"
    MODEL_LITE_T2V = "doubao-seedance-1-0-lite-t2v-250219"
    MODEL_LITE_I2V = "doubao-seedance-1-0-lite-i2v-250219"

    def base(self) -> str:
        return (self.settings.get("ark_base_url") or "https://ark.cn-beijing.volces.com/api/v3").rstrip("/")

    def model(self, has_image: bool) -> str:
        # 1.5 Pro 文生/图生都支持，所以不再按有没有图分模型
        custom = (self.settings.get("ark_model") or "").strip()
        if custom:
            # 顺手把已下线的旧模型名换成新的，避免用户一看就报错
            deprecated = {
                "doubao-seedance-1-0-lite-i2v-250428": self.MODEL_15_PRO,
                "doubao-seedance-1-0-lite-t2v-250428": self.MODEL_15_PRO,
                "doubao-seedance-1-0-pro-250528": self.MODEL_PRO_FAST,
            }
            return deprecated.get(custom, custom)
        return self.MODEL_15_PRO

    async def submit(self, req: Dict[str, Any]) -> str:
        image = req.get("image") or ""
        last_image = req.get("last_image") or ""
        content: List[Dict[str, Any]] = [{"type": "text", "text": req["prompt"]}]
        if image:
            content.append({"type": "image_url", "image_url": {"url": _image_ref(image)}, "role": "first_frame"})
        if last_image:
            content.append({"type": "image_url", "image_url": {"url": _image_ref(last_image)}, "role": "last_frame"})

        ratio = req.get("ratio") or "16:9"
        if image and ratio == "16:9":
            # 图生视频默认跟着图片比例走，别硬拉成 16:9
            ratio = "adaptive"
        body: Dict[str, Any] = {
            "model": req.get("model") or self.model(bool(image)),
            "content": content,
            "ratio": ratio,
            "duration": int(req.get("duration") or 5),
            "resolution": (req.get("resolution") or "720p").lower(),
        }
        if req.get("need_last_frame"):
            body["return_last_frame"] = True
        if req.get("generate_audio") is not None:
            body["generate_audio"] = bool(req["generate_audio"])

        data = await _http_json_async(
            self.base() + "/contents/generations/tasks", body, "POST", self.headers(), timeout=120
        )
        task_id = _deep_find(data, ("id", "task_id"))
        if not task_id:
            raise VideoGenError("火山方舟没有返回任务 id：%s" % json.dumps(data, ensure_ascii=False)[:300])
        return str(task_id)

    async def poll(self, task_id: str) -> Dict[str, Any]:
        data = await _http_json_async(
            "%s/contents/generations/tasks/%s" % (self.base(), task_id), None, "GET", self.headers(), timeout=60
        )
        return self.parse_status(data)


class DashScopeProvider(BaseProvider):
    """阿里云百炼 · 通义万相。"""

    name = "dashscope"
    label = "阿里云百炼 · 通义万相"

    def base(self) -> str:
        return (self.settings.get("dashscope_base_url") or "https://dashscope.aliyuncs.com").rstrip("/")

    def model(self, has_image: bool) -> str:
        key = "dashscope_model_i2v" if has_image else "dashscope_model_t2v"
        return (self.settings.get(key) or ("wanx2.1-i2v-turbo" if has_image else "wanx2.1-t2v-turbo")).strip()

    async def submit(self, req: Dict[str, Any]) -> str:
        image = req.get("image") or ""
        if image and not image.startswith(("http://", "https://")):
            raise VideoGenError(
                "阿里云百炼的图生视频要求图片是**公网可访问的地址**，不接受本地文件。\n"
                "建议改用「火山方舟 · 豆包 Seedance」（它支持本地图片直传），\n"
                "或者把图片传到一个图床、用图片链接再生成。"
            )
        body: Dict[str, Any] = {
            "model": req.get("model") or self.model(bool(image)),
            "input": {"prompt": req["prompt"]},
            "parameters": {
                "resolution": (req.get("resolution") or "720p").upper(),
                "duration": int(req.get("duration") or 5),
            },
        }
        if image:
            body["input"]["img_url"] = image
        headers = self.headers()
        headers["X-DashScope-Async"] = "enable"
        data = await _http_json_async(
            self.base() + "/api/v1/services/aigc/video-generation/video-synthesis",
            body, "POST", headers, timeout=120,
        )
        task_id = _deep_find(data, ("task_id", "id"))
        if not task_id:
            raise VideoGenError("百炼没有返回任务 id：%s" % json.dumps(data, ensure_ascii=False)[:300])
        return str(task_id)

    async def poll(self, task_id: str) -> Dict[str, Any]:
        data = await _http_json_async(
            "%s/api/v1/tasks/%s" % (self.base(), task_id), None, "GET", self.headers(), timeout=60
        )
        return self.parse_status(data)


PROVIDER_CLASSES = {"agnes": AgnesProvider, "ark": ArkProvider, "dashscope": DashScopeProvider}


# --------------------------------------------------------------------------
# 服务层
# --------------------------------------------------------------------------
def plan_segments(
    duration: int,
    max_duration: int,
    min_duration: int = 1,
    allowed: Optional[Sequence[int]] = None,
    chunk: int = 0,
) -> List[int]:
    """
    把目标时长切成若干段。

    * 供应商只接受离散时长（例如火山方舟 5 / 10 秒）时走贪心，尽量用满上限：
      15 秒 → [10, 5]
    * 供应商连续可调（例如 Agnes 4~12 秒）时均分，且每段都不低于最短限制：
      15 秒 + 上限 12 + 最短 4 → [8, 7]（不会切出 3 秒这种非法段）
    """
    duration = max(1, int(duration))
    max_d = max(1, int(max_duration))

    if allowed:
        values = sorted({int(v) for v in allowed if 0 < int(v) <= max_d}, reverse=True)
        if not values:
            values = [max_d]
        if duration <= values[0]:
            fit = [v for v in values if v <= duration]
            return [max(fit) if fit else min(values)]
        parts: List[int] = []
        left = duration
        while left > 0:
            pick = next((v for v in values if v <= left), min(values))
            parts.append(pick)
            left -= pick
        return parts

    if duration <= max_d:
        return [duration]

    min_d = max(1, int(min_duration))
    count = -(-duration // max_d)          # 向上取整
    while count > 1 and duration / count < min_d:
        count -= 1
    base, extra = divmod(duration, count)
    return [base + (1 if i < extra else 0) for i in range(count)]


class VideoService:
    def __init__(self, log: Optional[Callable[[str], None]] = None) -> None:
        self._log = log

    # ---------------- 供应商信息 ----------------
    @staticmethod
    def provider_list() -> List[Dict[str, Any]]:
        settings = store.load_settings()
        out = []
        for name, meta in config.VIDEO_PROVIDERS.items():
            out.append({
                "name": name,
                "label": meta["label"],
                "note": meta["note"],
                "max_duration": meta["max_duration"],
                "key_set": bool((settings.get(meta["key_field"]) or "").strip()),
                "key_field": meta["key_field"],
            })
        return out

    def _make_provider(self, name: str, settings: Dict[str, Any]) -> BaseProvider:
        cls = PROVIDER_CLASSES.get(name)
        if cls is None:
            raise VideoGenError("不认识的视频供应商：%s" % name)
        return cls(settings)

    # ---------------- 主流程 ----------------
    async def generate(
        self,
        req: Dict[str, Any],
        log: Optional[Callable[[str], None]] = None,
        cancel=None,
        progress: Optional[Callable[[int], None]] = None,
    ) -> Dict[str, Any]:
        say = log or self._log or (lambda m: None)

        def check() -> None:
            if cancel is not None and cancel.is_set():
                raise GenCancelled()

        def setp(pct: int) -> None:
            if progress:
                progress(pct)

        settings = store.load_settings()
        provider_name = (req.get("provider") or settings.get("video_provider") or "").strip()
        if not provider_name:
            raise VideoGenError(
                "还没选择视频生成供应商。请到「设置 → AI 视频生成」里选一个并填入 API Key。\n"
                "推荐「火山方舟 · 豆包 Seedance」，它支持本地图片直传。"
            )
        provider = self._make_provider(provider_name, settings)
        if not provider.api_key():
            field = config.VIDEO_PROVIDERS[provider_name]["key_field"]
            raise VideoGenError("供应商「%s」还没配置 API Key（设置里的 %s）" % (provider.label, field))

        prompt = (req.get("prompt") or "").strip()
        if not prompt:
            raise VideoGenError("需要一句提示词来描述你想要的画面")

        duration = int(req.get("duration") or settings.get("video_duration") or 5)
        if duration not in config.VIDEO_DURATIONS:
            duration = min(config.VIDEO_DURATIONS, key=lambda d: abs(d - duration))

        images = [i for i in (req.get("images") or []) if i]
        video_in = (req.get("video") or "").strip()

        # 用视频当素材 -> 抽第一帧
        if video_in and not images:
            check()
            images = [str(extract_first_frame(video_in, say))]

        if len(images) > 2:
            say("最多用前 2 张图（首帧 + 尾帧），多余的忽略")
            images = images[:2]

        # ★ 用户反馈：一键成片总是「Agnes AI 要求图片是公网可访问的地址」。
        #   原因：一键成片截的是**本地图片**，而 Agnes / 百炼只吃公网 URL。
        #   现在自动把本地图传到我们自己的更新服务器，换成公网地址。
        if images and provider_name in ("agnes", "dashscope"):
            try:
                from core import img_host

                _new = []
                for _img in images:
                    _one = str(_img or "")
                    if _one and not _one.startswith(("http://", "https://")):
                        say("  本地图片需要先转成公网地址…")
                        _url = img_host.publicize(_one, say)
                        if _url:
                            _new.append(_url)
                            continue
                        say("  ⚠ 转公网地址失败，仍尝试用本地路径（多半会被拒绝）")
                    _new.append(_one)
                images = _new
            except Exception as exc:
                say("  转公网地址出错（继续）：%s" % str(exc)[:60])

        first_image = images[0] if images else ""
        last_image = images[1] if len(images) > 1 else ""

        segments = plan_segments(
            duration, provider.max_duration, provider.min_duration, provider.allowed_durations
        )
        say("供应商：%s" % provider.label)
        total = sum(segments)
        say("目标时长：%d 秒 → 分 %d 段生成（%s，合计 %d 秒）"
            % (duration, len(segments), " + ".join("%ds" % s for s in segments), total))
        if total != duration:
            say("⚠ 受供应商可用时长限制，成品实际是 %d 秒" % total)
        if len(segments) > 1:
            say("提示：分段生成会尽量用尾帧串接保持连续，但拼接处仍可能有细微跳变")
        if len(segments) > 1 and not find_ffmpeg():
            raise VideoGenError(
                "要生成 %d 秒需要把 %d 段拼起来，但没找到 ffmpeg。\n"
                "在「设置 → AI 视频生成」里点「一键下载 ffmpeg」（约 90MB）即可；\n"
                "或者改成生成 5 秒 / 10 秒。" % (duration, len(segments))
            )

        session = "%s_%s" % (time.strftime("%Y%m%d_%H%M%S"), uuid.uuid4().hex[:4])
        made: List[Path] = []
        chain_image = first_image
        try:
            for idx, seg in enumerate(segments, 1):
                check()
                setp(int(5 + (idx - 1) / len(segments) * 75))
                say("—— 第 %d/%d 段（%d 秒）——" % (idx, len(segments), seg))
                need_last = len(segments) > 1 and idx < len(segments) and provider.name == "ark"

                task_req = {
                    "prompt": prompt,
                    "duration": seg,
                    "resolution": req.get("resolution") or settings.get("video_resolution") or "720p",
                    "ratio": req.get("ratio") or settings.get("video_ratio") or "16:9",
                    "image": chain_image,
                    "last_image": last_image if idx == len(segments) else "",
                    "need_last_frame": need_last,
                    "model": req.get("model") or "",
                }
                if not task_req["image"]:
                    task_req["image"] = ""

                task_id = await provider.submit(task_req)
                say("已提交任务：%s，等待生成…" % task_id)

                info = await self._wait(provider, task_id, say, cancel)
                video_url = info.get("video_url")
                if not video_url:
                    raise VideoGenError("任务成功但没有拿到视频地址：%s" % json.dumps(info, ensure_ascii=False)[:300])

                seg_path = config.GEN_DIR / ("%s_p%d.mp4" % (session, idx))
                say("正在下载第 %d 段…" % idx)
                await asyncio.to_thread(_download, video_url, seg_path, provider.headers())
                made.append(seg_path)

                if need_last:
                    nxt = info.get("last_frame_url")
                    if nxt:
                        say("已取到尾帧，用它保证下一段画面接得上")
                        chain_image = nxt
                    else:
                        say("⚠ 供应商没返回尾帧，下一段会以原图/无图开始，画面可能不连续")
                        chain_image = first_image

            setp(85)
            if len(made) == 1:
                final = made[0]
            else:
                final = config.GEN_DIR / ("%s_merged.mp4" % session)
                await asyncio.to_thread(concat_videos, made, final, say)

            setp(92)
            config.ensure_dirs()
            kind = "i2v" if first_image else "t2v"
            out_name = "ai_%s_%ds_%s.mp4" % (time.strftime("%Y%m%d_%H%M%S"), duration, kind)
            out_path = config.UPLOAD_DIR / out_name
            shutil.move(str(final), str(out_path))
            size = out_path.stat().st_size
            say("✅ 生成完成：%s（%.1f MB）" % (out_name, size / 1048576))
            setp(100)
            return {
                "ok": True,
                "name": out_name,
                "path": str(out_path),
                "rel_path": str(out_path.relative_to(config.ROOT)).replace("\\", "/"),
                "size": size,
                "size_text": "%.1f MB" % (size / 1048576),
                "duration": duration,
                "provider": provider.label,
                "kind": kind,
                "segments": len(segments),
                "original_name": out_name,
                "file_type": "video",
                "kind_label": "video",
            }
        finally:
            # 清掉中间分段（生成失败也不留垃圾）
            for p in made:
                try:
                    if p.exists() and (not p.name.endswith("_merged.mp4")):
                        p.unlink()
                except Exception:
                    pass
            for extra in config.GEN_DIR.glob("%s_*" % session):
                try:
                    extra.unlink()
                except Exception:
                    pass

    async def _wait(self, provider: BaseProvider, task_id: str, say, cancel) -> Dict[str, Any]:
        deadline = time.monotonic() + config.VIDEO_POLL_TIMEOUT
        last_status = ""
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                raise GenCancelled()
            info = await provider.poll(task_id)
            status = info.get("status", "running")
            if status != last_status:
                last_status = status
                say("状态：%s" % {"queued": "排队中", "running": "生成中", "succeeded": "已完成"}.get(status, status))
            if status == "succeeded":
                return info
            if status == "failed":
                raise VideoGenError("生成失败：%s" % info.get("message", "供应商未给出原因"))
            await asyncio.sleep(config.VIDEO_POLL_INTERVAL)
        raise VideoGenError(
            "等待生成超时（%d 秒）。任务可能还在跑，可以稍后到供应商控制台看看。"
            % config.VIDEO_POLL_TIMEOUT
        )
