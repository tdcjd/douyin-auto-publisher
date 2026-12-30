# -*- coding: utf-8 -*-
"""把一段文案/台词合成音频（通义 qwen3-tts-flash）。

用法：
    path = await synthesize("这款衣服真的很好看", api_key="sk-xxx",
                            voice="Cherry", rate=1.0, target_seconds=8)

流程：HTTP 调 DashScope → 拿 audio.url → 下载到 data/uploads → 按需控长/变速。
失败一律抛 TTSError，由上层决定是否退回豆包原声。
"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

import config


class TTSError(Exception):
    pass


def _post(url: str, payload: Dict[str, Any], api_key: str, timeout: float = 60.0) -> Dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": "Bearer %s" % api_key,
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise TTSError("调用语音合成失败：HTTP %s %s" % (exc.code, body or exc.reason))
    except Exception as exc:
        raise TTSError("调用语音合成失败：%s" % str(exc)[:160])


def _download(url: str, out: Path, timeout: float = 120.0) -> Path:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = resp.read()
    except Exception as exc:
        raise TTSError("下载合成音频失败：%s" % str(exc)[:140])
    if not data or len(data) < 2000:
        raise TTSError("合成音频太小（%d 字节）" % len(data or b""))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return out


def _fit_audio(src: Path, target_seconds: float, rate: float) -> Path:
    """按目标时长/语速处理音频（用 ffmpeg）。"""
    from core import videoopt as _vo

    dst = src.with_name("tts_fit_%s.m4a" % uuid.uuid4().hex[:6])
    filters = []
    if rate and abs(rate - 1.0) > 0.01:
        # atempo 只支持 0.5~2.0，超出就串联
        r = max(0.5, min(2.0, float(rate)))
        filters.append("atempo=%.3f" % r)
    vf = (",".join(filters) + "," if filters else "")
    cmd = [str(_vo.ffmpeg_exe()), "-hide_banner", "-y", "-i", str(src)]
    if vf:
        cmd += ["-filter:a", vf.rstrip(",")]
    if target_seconds and target_seconds > 0.5:
        cmd += ["-t", "%.2f" % float(target_seconds)]
    cmd += ["-c:a", "aac", "-b:a", "192k", str(dst)]
    try:
        r0 = _vo._run_hidden(cmd, timeout=300)
    except Exception as exc:
        raise TTSError("处理合成音频失败：%s" % str(exc)[:120])
    if not dst.is_file() or dst.stat().st_size < 2000:
        err = (getattr(r0, "stderr", "") or "")[-160:]
        raise TTSError("处理合成音频失败：%s" % err.strip()[:140])
    return dst


def _volc_call(text: str, api_key: str, speaker: str, instruct: str = "") -> bytes:
    """火山豆包语音 2.0：返回 mp3 字节。"""
    payload = {"user": {"uid": "douyin_publisher"},
               "req_params": {"text": text, "speaker": speaker,
                              "audio_params": {"format": "mp3", "sample_rate": 24000}}}
    if instruct:
        # ★ 语音指令（火山 2.0 支持）：控制语气/停顿/带货感
        payload["req_params"]["instruct"] = instruct
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        getattr(config, "VOLC_TTS_URL"), data=body, method="POST",
        headers={"X-Api-Key": api_key,
                 "X-Api-Resource-Id": getattr(config, "VOLC_RESOURCE_ID", "seed-tts-2.0"),
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = resp.read()
    except urllib.error.HTTPError as exc:
        msg = ""
        try:
            msg = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise TTSError("火山语音合成失败：HTTP %s %s" % (exc.code, msg))
    except Exception as exc:
        raise TTSError("火山语音合成失败：%s" % str(exc)[:140])
    if not data or len(data) < 200:
        raise TTSError("火山返回空内容")
    # ★ 火山返回的是"逐行 JSON"，音频在每行的 data（base64）里
    try:
        head = data[:1]
        if head == b"{":
            import base64 as _b64
            chunks = []
            for line in data.decode("utf-8", "replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                code = obj.get("code")
                # 火山的成功码有 0 / 20000000 等；只有 >=40000000 才是错误
                try:
                    _bad = int(code) >= 40000000
                except Exception:
                    _bad = code not in (0, None)
                if _bad:
                    raise TTSError("火山返回错误：%s %s"
                                   % (code, str(obj.get("message"))[:120]))
                b64 = obj.get("data")
                if b64:
                    try:
                        chunks.append(_b64.b64decode(b64))
                    except Exception:
                        pass
            audio = b"".join(chunks)
            if len(audio) < 2000:
                raise TTSError("火山没有返回音频数据")
            return audio
    except TTSError:
        raise
    except Exception:
        pass
    return data


async def _volc_synthesize(text: str, api_key: str, speaker: str,
                           rate: float, target_seconds: float, log=None,
                           instruct: str = "") -> Path:
    say = log or (lambda m: None)
    say("  调用火山豆包语音 2.0（音色 %s，%d 字）…" % (speaker, len(text)))
    data = await asyncio.to_thread(_volc_call, text, api_key, speaker, instruct)
    out = config.UPLOAD_DIR / ("tts_%s.mp3" % time.strftime("%Y%m%d_%H%M%S"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    say("  语音已生成：%s（%.1f KB）" % (out.name, len(data) / 1024))
    r = float(rate or getattr(config, "TTS_RATE", 1.0) or 1.0)
    tg = float(target_seconds or 0)
    if abs(r - 1.0) > 0.01 or tg > 0.5:
        out = await asyncio.to_thread(_fit_audio, out, tg, r)
        say("  已按设置处理语音（语速 %.2f，目标 %.1f 秒）" % (r, tg))
    return out


async def synthesize(text: str, api_key: str = "", voice: str = "",
                     language: str = "", rate: float = 0.0,
                     target_seconds: float = 0.0,
                     log=None) -> Path:
    """一段文字 → 音频文件（.m4a）。失败抛 TTSError。"""
    say = log or (lambda m: None)
    txt = (text or "").strip()
    if not txt:
        raise TTSError("文案是空的")
    limit = int(getattr(config, "TTS_MAX_CHARS", 600) or 600)
    if len(txt) > limit:
        txt = txt[:limit]
        say("  文案超过 %d 字，已截断" % limit)
    _st = {}
    try:
        from core import store as _store
        _st = _store.load_settings() or {}
    except Exception:
        _st = {}
    provider = str(_st.get("tts_provider") or getattr(config, "TTS_PROVIDER", "qwen")).lower()
    if provider == "volc":
        vkey = str(_st.get("volc_api_key") or api_key or "").strip()
        if not vkey:
            raise TTSError("火山语音没配置 API Key（设置页 → 语音合成 → 火山）")
        spk = str(voice or _st.get("volc_speaker")
                  or (getattr(config, "VOLC_VOICES", [""]) or [""])[0])
        return await _volc_synthesize(txt, vkey, spk, rate, target_seconds,
                                     log=say,
                                     instruct=str(_st.get("tts_instruct") or ""))

    key = (api_key or "").strip()

    payload = {
        "model": getattr(config, "TTS_MODEL", "qwen3-tts-flash"),
        "input": {
            "text": txt,
            "voice": (voice or getattr(config, "TTS_VOICE", "Cherry")),
        },
    }
    lang = (language or getattr(config, "TTS_LANGUAGE", "Chinese") or "").strip()
    if lang and lang.lower() != "auto":
        payload["input"]["language_type"] = lang

    base = getattr(config, "TTS_API_BASE", "https://dashscope.aliyuncs.com/api/v1")
    url = base.rstrip("/") + "/services/aigc/multimodal-generation/generation"
    say("  调用 %s 合成语音（音色 %s，%d 字）…"
        % (payload["model"], payload["input"]["voice"], len(txt)))
    res = await asyncio.to_thread(_post, url, payload, key)
    code = res.get("status_code") or res.get("code")
    audio = (((res.get("output") or {}).get("audio")) or {})
    aurl = str(audio.get("url") or "").strip()
    if not aurl:
        raise TTSError("接口没返回音频地址：%s"
                       % (str(res.get("message") or code)[:120]))
    out = config.UPLOAD_DIR / ("tts_%s.wav" % time.strftime("%Y%m%d_%H%M%S"))
    await asyncio.to_thread(_download, aurl, out)
    say("  语音已生成：%s" % out.name)

    r = float(rate or getattr(config, "TTS_RATE", 1.0) or 1.0)
    t = float(target_seconds or getattr(config, "TTS_TARGET_SECONDS", 0) or 0)
    if abs(r - 1.0) > 0.01 or t > 0.5:
        out = await asyncio.to_thread(_fit_audio, out, t, r)
        say("  已按设置处理语音（语速 %.2f，目标 %.1f 秒）：%s"
            % (r, t, out.name))
    return out
