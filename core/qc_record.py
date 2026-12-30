# -*- coding: utf-8 -*-
"""
千川「点击录制 / 回放」——你亲手演示一遍，我记住顺序再复现。

用户要求（2026-10-26）：
  「再找不到你就搞一个记录我的点击顺序的，打开页面后让我给你亲自演示点击，
    你记住我点击的顺序再复现」

用法：
  ① 前端点「开始录制（我亲自点）」→ 打开千川窗口，监听所有点击
  ② 你在窗口里按正常顺序点：选择商品 → 商品行 → 添加视频 → 视频 → 发布计划
  ③ 点「结束并保存」→ 步骤存到 data/qc_steps.json
  ④ 以后「提交任务」时优先按这个步骤序列回放（找不到元素才用坐标兜底）
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

STEPS_FILE = config.DATA_DIR / "qc_steps.json"
_lock = threading.RLock()

# 注入到页面的监听器：把每次点击的"文本 + 标签 + 坐标"记到 window.__qc
JS_INSTALL = """
() => {
  if (window.__qcInstalled) return window.__qcRec.length;
  window.__qcInstalled = true;
  window.__qcRec = [];
  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const pathOf = (el) => {
    const parts = [];
    let p = el, n = 0;
    while (p && n < 5) {
      let s = p.tagName ? p.tagName.toLowerCase() : '';
      if (p.id) s += '#' + p.id;
      const cls = String(p.className || '').split(/\\s+/).filter(Boolean).slice(0, 2);
      if (cls.length) s += '.' + cls.join('.');
      parts.unshift(s);
      p = p.parentElement; n++;
    }
    return parts.join(' > ');
  };
  document.addEventListener('click', (ev) => {
    const el = ev.target;
    if (!el) return;
    const t = norm(el.innerText || el.value || el.placeholder || '');
    window.__qcRec.push({
      t: new Date().toTimeString().slice(0, 8),
      text: t.slice(0, 60),
      tag: (el.tagName || '').toLowerCase(),
      cls: String(el.className || '').slice(0, 80),
      path: pathOf(el),
      x: Math.round(ev.clientX),
      y: Math.round(ev.clientY),
      sx: Math.round(ev.pageX),
      sy: Math.round(ev.pageY),
    });
  }, true);
  return 0;
}
"""

JS_COLLECT = "() => (window.__qcRec || []).slice()"


def _now() -> str:
    return time.strftime("%H:%M:%S")


class Recorder:
    def __init__(self) -> None:
        self.account_id = ""
        self.steps: List[Dict[str, Any]] = []
        self.active = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._seen = 0
        self._page_seen: Dict[str, int] = {}

    # ---------------- 开始 ----------------
    def start(self, account_id: str, browser) -> Dict[str, Any]:
        with _lock:
            if self.active:
                return {"ok": False, "error": "已经在录制了"}
            self.account_id = account_id
            self.steps = []
            self._seen = 0
            self._page_seen = {}
            self.active = True
            self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, args=(browser,), name="qc-recorder", daemon=True)
        self._thread.start()
        return {"ok": True, "message": "开始录制：请在弹出的千川窗口里按顺序点"}

    def stop(self) -> Dict[str, Any]:
        with _lock:
            self.active = False
            self._stop.set()
            steps = list(self.steps)
        try:
            STEPS_FILE.parent.mkdir(parents=True, exist_ok=True)
            STEPS_FILE.write_text(
                json.dumps({"account_id": self.account_id,
                            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "steps": steps}, ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception:
            pass
        return {"ok": True, "count": len(steps),
                "message": "已保存 %d 步到 data/qc_steps.json" % len(steps)}

    def status(self) -> Dict[str, Any]:
        with _lock:
            return {"active": self.active, "count": len(self.steps),
                    "steps": list(self.steps)[-80:]}

    # ---------------- 录制线程 ----------------
    def _run(self, browser) -> None:
        """
        录制线程：给**每一个**千川页面都装监听，然后每秒收集一次。

        之前的问题：
          · 注入脚本里写了 time_now()（JS 里没这个函数）-> 每次点击都抛错
            -> 一条都记不到（用户反馈"点完了 0 步"）
          · 只给第一个页面装了监听，用户在新标签页里点，也没人记
        """
        import traceback

        from core.runner import RUNNER

        def _log_err(msg: str) -> None:
            try:
                f = config.DATA_DIR / "logs" / "qc_record.log"
                f.parent.mkdir(parents=True, exist_ok=True)
                with open(f, "a", encoding="utf-8") as fh:
                    fh.write("[%s] %s\n" % (_now(), msg))
            except Exception:
                pass

        ctx = None
        try:
            ctx, page = RUNNER.run(browser.open_context(self.account_id),
                                  timeout=90)
            # ★ 关键：把监听器注册成"初始化脚本"——
            #   这样**每个新页面、每个新 iframe 一打开就自动带上监听**，
            #   不靠事后 evaluate 注入（用户在新标签页里点就不会漏记）。
            try:
                RUNNER.run(ctx.add_init_script(JS_INSTALL), timeout=20)
                _log_err("已注册初始化脚本（覆盖所有页面/框架）")
            except Exception as exc:
                _log_err("注册初始化脚本失败：%s" % str(exc)[:80])
            RUNNER.run(page.goto(config.QC_HOME, wait_until="domcontentloaded",
                                 timeout=60_000), timeout=90)
            # ★ 2026-11-02 用户反馈「点录制没有出现窗口」：
            #   把窗口提到最前，并记下当前页面，方便确认窗口确实开了
            try:
                RUNNER.run(page.bring_to_front(), timeout=20)
            except Exception as exc:
                _log_err("置顶窗口失败：%s" % str(exc)[:60])
            try:
                _u = str(page.url or "")
                _t = ""
                try:
                    _t = RUNNER.run(page.title(), timeout=15) or ""
                except Exception:
                    pass
                _log_err("已打开千川首页，开始监听点击（窗口已置顶）：%s | %s"
                         % (_u[:60], _t[:30]))
            except Exception:
                _log_err("已打开千川首页，开始监听点击（窗口已置顶）")
            while not self._stop.is_set():
                # ① 给每个页面都装一次（幂等：装过就返回）
                pages = []
                try:
                    pages = list(ctx.pages)
                except Exception:
                    pages = [page]
                total = 0
                for pg in pages:
                    try:
                        u = str(pg.url or "")
                    except Exception:
                        continue
                    if not u or u == "about:blank":
                        continue
                    # 每个页面 + 每个 iframe 都装（幂等）
                    for fr in [pg] + list(getattr(pg, "frames", []) or []):
                        try:
                            RUNNER.run(fr.evaluate(JS_INSTALL), timeout=8)
                        except Exception:
                            pass
                    try:
                        got = RUNNER.run(pg.evaluate(JS_COLLECT), timeout=10) or []
                    except Exception as exc:
                        _log_err("收集失败 %s: %s" % (u[:60], str(exc)[:80]))
                        got = []
                    if got:
                        # 每个页面各自计数，用 (url, index) 去重
                        key = u
                        seen = self._page_seen.get(key, 0)
                        if len(got) > seen:
                            with _lock:
                                self.steps.extend(got[seen:])
                            self._page_seen[key] = len(got)
                            total += len(got) - seen
                if total:
                    _log_err("本轮新记录 %d 步，累计 %d" % (total, len(self.steps)))
                time.sleep(1.0)
        except Exception:
            _log_err("录制线程异常：\n" + traceback.format_exc()[-800:])
        finally:
            # ★ 用户反馈："录制被强制关闭了" —— 录制结束时**不再关窗口**，
            #   窗口留给你看/继续操作，你想关自己关。
            _log_err("录制线程结束（窗口保留，不强制关闭）")


RECORDER = Recorder()


# ---------------- 回放 ----------------
def load_steps() -> List[Dict[str, Any]]:
    try:
        if STEPS_FILE.is_file():
            d = json.loads(STEPS_FILE.read_text(encoding="utf-8"))
            return list(d.get("steps") or [])
    except Exception:
        pass
    return []


async def replay(page, steps: List[Dict[str, Any]], log=None) -> int:
    """
    按录下来的步骤依次点击。

    用户反馈："录制成功但回放失败" —— 原来只用 exact 文字匹配 + 视口坐标，
    千川的文字常带空格/图标、坐标也受滚动影响。现在：
      ① 文字匹配改成"包含"，并试遍所有 frame / 页面
      ② 点不到就用**页面坐标**(sx,sy) 点，再退到视口坐标
      ③ 每步都写日志（成功/失败原因），方便定位是哪一步
    """
    import asyncio

    lg = log or (lambda m: None)
    done = 0
    for i, st in enumerate(steps, 1):
        txt = (st.get("text") or "").strip()
        vx, vy = int(st.get("x") or 0), int(st.get("y") or 0)
        px, py = int(st.get("sx") or 0), int(st.get("sy") or 0)
        hit = False
        why = ""

        # ★ 分析录制数据发现：有些步骤 text 是空的（比如点视频缩略图 img），
        #   这种步骤**不能靠坐标**（页面坐标 ≠ 视口坐标），直接跳过并记下来。
        if not txt:
            lg('    ↷ 第 %d 步没有文字（%s），跳过（坐标点不准）'
               % (i, st.get('tag') or '?'))
            await asyncio.sleep(0.3)
            continue

        # ① 文字匹配（包含即可）
        if txt:
            for pg in [page] + _extra_pages(page):
                for fr in _frames(pg):
                    try:
                        loc = fr.get_by_text(txt, exact=False)
                        if await loc.count():
                            await loc.first.click(timeout=4000)
                            hit = True
                            break
                    except Exception:
                        pass
                    if not hit:
                        try:
                            hit = bool(await fr.evaluate(
                                """([t]) => {
                                  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                                  const key = norm(t).slice(0, 20);   // 长文本只取开头，避免 ID 干扰
                                  const els = [...document.querySelectorAll(
                                    'div,span,a,button,li,label')];
                                  const hits = els.filter((el) => {
                                    const x = norm(el.innerText);
                                    return x && x.indexOf(key) >= 0 && x.length < 120;
                                  });
                                  if (!hits.length) return false;
                                  hits[0].click();
                                  return true;
                                }""", [txt]))
                        except Exception:
                            hit = False
                    if hit:
                        break
                if hit:
                    break

        # ② 坐标兜底
        if not hit and (px or py):
            try:
                await page.mouse.click(px, py)
                hit = True
            except Exception as exc:
                why = str(exc)[:40]
        if not hit and (vx or vy):
            try:
                await page.mouse.click(vx, vy)
                hit = True
            except Exception as exc:
                why = str(exc)[:40]

        if hit:
            done += 1
            lg("    ▶ 第 %d 步 OK：%s" % (i, (txt or "(%d,%d)" % (px, py))[:40]))
        else:
            lg("    ✗ 第 %d 步失败：%s %s"
               % (i, (txt or "(%d,%d)" % (px, py))[:40], why))
        await asyncio.sleep(1.5)
    lg("    回放完成：%d/%d 步成功" % (done, len(steps)))
    return done


def _extra_pages(page):
    try:
        return [p for p in page.context.pages if p is not page]
    except Exception:
        return []


def _frames(page):
    try:
        return [page] + [f for f in page.frames if f is not page]
    except Exception:
        return [page]
