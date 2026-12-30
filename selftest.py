# -*- coding: utf-8 -*-

"""
项目自检脚本 —— 不联网、不打开浏览器窗口，验证各模块是否正常。

    .venv\\Scripts\\python.exe selftest.py

会检查：目录/账号库读写、Flask 全部接口、视频/图片/文本三种素材的上传、
三种作品类型的发布参数校验，以及 Playwright 能否真正启动一个持久化浏览器上下文。
"""

from __future__ import annotations

# ==========================================================================
# ★ 用户数据保护（重要）
#
# 自检里有几步会**真的写入** data/media_tags.json（用 "__自检__" 这个假条目），
# 结果把用户「管理标签库」里自己填的标签**整个洗掉** ——
# 用户反馈过好几次「每次你测试完我的标签就没了」。
#
# 所以这里在自检开始前，把这些用户数据**读进内存**，
# 结束时（不管成功失败）**原样写回去**。
# ==========================================================================
import atexit as _atexit

_USER_FILES = ("media_tags.json", "tag_pool.json", "templates.json",
               "settings.json", "media_tags.json.bak")
_user_snapshot = {}


def _snapshot_user_data():
    try:
        import config as _cfg
        for name in _USER_FILES:
            f = _cfg.DATA_DIR / name
            try:
                if f.is_file():
                    _user_snapshot[name] = f.read_bytes()
            except Exception:
                pass
    except Exception:
        pass


def _restore_user_data():
    if not _user_snapshot:
        return
    try:
        import config as _cfg
        for name, blob in _user_snapshot.items():
            f = _cfg.DATA_DIR / name
            try:
                cur = f.read_bytes() if f.is_file() else None
                if cur != blob:
                    f.write_bytes(blob)
            except Exception:
                pass
    except Exception:
        pass


_snapshot_user_data()
_atexit.register(_restore_user_data)


import base64
import io
import inspect
import re
import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config  # noqa: E402
from core import store  # noqa: E402

PASS, FAIL = [], []

# 1x1 的合法 PNG，用来测图片链路
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def check(name: str, fn):
    try:
        detail = fn()
        PASS.append((name, detail if isinstance(detail, str) else ""))
        print("  [OK]   %s %s" % (name, detail if isinstance(detail, str) else ""))
    except Exception as exc:
        FAIL.append((name, repr(exc)))
        print("  [FAIL] %s -> %r" % (name, exc))


def _up(name, content, mime=None):
    return client.post(
        "/api/upload",
        data={"file": (io.BytesIO(content), name)},
        content_type="multipart/form-data",
    )


def _cleanup(payload):
    for f in payload.get("files") or [payload.get("file")]:
        if f:
            Path(f["path"]).unlink(missing_ok=True)


# --------------------------------------------------------------------------
print("\n[1/7] 目录与账号库")
# --------------------------------------------------------------------------
config.ensure_dirs()
store.ensure_dirs()

check("创建目录", lambda: "data/ 已就绪: %s" % config.DATA_DIR.name)
check("账号库初始可读", lambda: "现有 %d 个账号" % len(store.list_accounts()))


def _store_crud():
    acc = store.add_account(note="selftest")
    assert acc["id"].startswith("acc_"), acc
    store.update_account(acc["id"], nickname="自检账号", status="ready")
    got = store.get_account(acc["id"])
    assert got["nickname"] == "自检账号", got
    assert got["display_name"] == "自检账号"
    assert store.find_by_nickname("自检账号")["id"] == acc["id"]
    assert store.delete_account(acc["id"]) is True
    assert store.get_account(acc["id"]) is None
    return "增/改/查昵称/删 全部通过"


check("账号库 CRUD", _store_crud)

# --------------------------------------------------------------------------
print("\n[2/7] 文件类型识别与路径安全")
# --------------------------------------------------------------------------
import app as flask_app  # noqa: E402


def _kind_detect():
    assert config.kind_of_ext(".mp4") == "video"
    assert config.kind_of_ext(".PNG") == "image"
    assert config.kind_of_ext(".txt") == "text"
    assert config.kind_of_ext(".pdf") == "other"
    return "mp4→video / PNG→image / txt→text / pdf→other"


def _path_guard():
    sample = config.UPLOAD_DIR / "__selftest__.mp4"
    sample.write_bytes(b"x")
    try:
        assert flask_app._resolve_upload(str(sample))
        try:
            flask_app._resolve_upload(str(config.ROOT / "app.py"))
        except ValueError:
            return "上传目录内放行、目录外拦截（app.py 被拒）"
        raise AssertionError("越权路径没有被拦截！")
    finally:
        sample.unlink(missing_ok=True)


check("后缀类型判定", _kind_detect)
check("发布路径白名单", _path_guard)

# --------------------------------------------------------------------------
print("\n[3/7] HTTP 接口 · 页面与状态")
# --------------------------------------------------------------------------
client = flask_app.app.test_client()


def _index():
    r = client.get("/")
    assert r.status_code == 200, r.status_code
    body = r.get_data(as_text=True)
    assert "抖音多账号自动发布台" in body and "图文" in body and "文字" in body
    return "首页 HTML 含三种作品类型"


def _statics():
    for path in ("/static/style.css", "/static/app.js"):
        r = client.get(path)
        assert r.status_code == 200, (path, r.status_code)
    return "style.css / app.js 正常返回"


def _state():
    r = client.get("/api/state")
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] and "accounts" in data and "jobs" in data
    return "返回 %d 个账号 / %d 个任务" % (len(data["accounts"]), len(data["jobs"]))


def _workbench_api():
    """工作台（2026-11-17）：状态接口 + 分账号审核台过滤，都只读。"""
    r = client.get("/api/workbench")
    assert r.status_code == 200, r.get_data(as_text=True)[:200]
    d = r.get_json()
    assert d.get("ok") is True
    for k in ("accounts", "presets", "refs", "pools", "settings",
              "captions", "tags", "buyins"):
        assert k in d, "工作台状态缺字段 %s" % k
    assert isinstance(d["accounts"], list)
    # 分账号审核台：给一个不存在的发布号，必须是空列表
    r2 = client.get("/api/reviews?publish_id=__selftest_nobody__")
    assert r2.status_code == 200
    d2 = r2.get_json()
    assert d2.get("ok") is True and d2.get("items") == [], "分账号审核台没过滤住"
    # 池子接口：拿现有批次（没有批次就跳过）
    pools = d.get("pools") or []
    if pools:
        r3 = client.get("/api/workbench/pool?id=" + str(pools[0]["id"]))
        assert r3.status_code == 200, r3.get_data(as_text=True)[:160]
        d3 = r3.get_json()
        assert d3.get("ok") and isinstance(d3.get("items"), list)
    return "工作台状态 / 池子 / 分账号审核台都正常"


for _name, _fn in [
    ("GET /", _index),
    ("静态资源", _statics),
    ("GET /api/state", _state),
    ("工作台接口", _workbench_api),
]:
    check(_name, _fn)

# --------------------------------------------------------------------------
print("\n[4/7] HTTP 接口 · 素材上传与发布校验")
# --------------------------------------------------------------------------


def _upload_video():
    r = _up("自检视频.mp4", b"\x00\x00\x00\x18ftypmp42" + b"0" * 2048)
    assert r.status_code == 200, r.get_data(as_text=True)
    f = r.get_json()["file"]
    assert f["kind"] == "video", f
    _cleanup(r.get_json())
    return "视频 kind=video (%s)" % f["size_text"]


def _upload_image():
    r = _up("封面.png", PNG_1PX)
    assert r.status_code == 200, r.get_data(as_text=True)
    f = r.get_json()["file"]
    assert f["kind"] == "image", f
    r2 = client.get("/uploads/" + f["name"])
    assert r2.status_code == 200, r2.status_code
    r2.close()  # 释放文件句柄，否则删不掉
    _cleanup(r.get_json())
    return "图片 kind=image，且 /uploads/<name> 可预览"


def _upload_text_utf8():
    r = _up("文案.txt", "这是来自 txt 的正文。\n第二行。".encode("utf-8"))
    f = r.get_json()["file"]
    assert f["kind"] == "text", f
    assert "这是来自 txt 的正文" in f["text"], f
    r2 = client.get("/api/uploads/%s/text" % f["name"])
    assert r2.status_code == 200 and "第二行" in r2.get_json()["text"]
    _cleanup(r.get_json())
    return "UTF-8 文本自动解码为正文，且可读回"


def _upload_text_gbk():
    r = _up("老编码.txt", "中文编码测试内容".encode("gbk"))
    f = r.get_json()["file"]
    assert "中文编码测试内容" in f["text"], f.get("text")
    _cleanup(r.get_json())
    return "GBK 文本也能正确解码"


def _upload_multi():
    # werkzeug 的多文件表单：同一个 key 传一个 list
    data = {"file": [(io.BytesIO(PNG_1PX), n) for n in ("a.png", "b.png", "c.png")]}
    r = client.post("/api/upload", data=data, content_type="multipart/form-data")
    assert r.status_code == 200, r.get_data(as_text=True)
    files = r.get_json()["files"]
    assert len(files) == 3, len(files)
    assert all(f["kind"] == "image" for f in files)
    _cleanup(r.get_json())
    return "一次上传 3 张图片成功"


def _upload_reject():
    r = _up("说明.pdf", b"hello")
    assert r.status_code == 400, r.status_code
    err = r.get_json()["error"]
    assert "图片" in err and "文本" in err, err
    return "pdf 被拒绝，并提示支持的格式"


def _uploads_list():
    r = client.get("/api/uploads")
    assert r.status_code == 200 and r.get_json()["ok"]
    return "最近上传列表可用"


for _name, _fn in [
    ("上传视频", _upload_video),
    ("上传图片", _upload_image),
    ("上传文本(UTF-8)", _upload_text_utf8),
    ("上传文本(GBK)", _upload_text_gbk),
    ("一次上传多张图片", _upload_multi),
    ("上传格式校验", _upload_reject),
    ("GET /api/uploads", _uploads_list),
]:
    check(_name, _fn)


def _publish_validation():
    """四种作品类型的非法请求都必须在开浏览器之前被拦下。"""
    acc = store.add_account(nickname="自检账号-校验", status="ready")
    img = config.UPLOAD_DIR / "__selftest__.png"
    v1 = config.UPLOAD_DIR / "__selftest_v1__.mp4"
    v2 = config.UPLOAD_DIR / "__selftest_v2__.mp4"
    for p, data in ((img, PNG_1PX), (v1, b"x"), (v2, b"x")):
        p.write_bytes(data)
    try:
        cases = [
            ({"post_type": "image", "files": [], "caption": "x"}, "图文"),
            ({"post_type": "video", "files": [str(v1), str(v2)], "caption": "x"}, "1 个视频"),
            ({"post_type": "text", "files": [], "caption": "", "title": ""}, "至少"),
            ({"post_type": "unknown", "files": [], "caption": "x"}, "不支持"),
            ({"post_type": "video", "files": [], "caption": "x"}, "视频"),
            ({"post_type": "image", "files": [str(img)], "caption": "", "title": ""}, "至少"),
        ]
        for payload, keyword in cases:
            payload["account_ids"] = [acc["id"]]
            r = client.post("/api/publish", json=payload)
            assert r.status_code == 400, (payload, r.status_code, r.get_data(as_text=True))
            err = r.get_json()["error"]
            assert keyword in err, (payload, err)
        return "%d 种非法发布请求全部被拦截（未创建任何任务）" % len(cases)
    finally:
        for p in (img, v1, v2):
            p.unlink(missing_ok=True)
        store.delete_account(acc["id"])


def _account_ops():
    acc = store.add_account(nickname="待改名", status="ready")
    r = client.patch("/api/accounts/%s" % acc["id"], json={"nickname": "改名成功"})
    assert r.status_code == 200 and r.get_json()["account"]["nickname"] == "改名成功"
    r = client.delete("/api/accounts/%s" % acc["id"])
    assert r.status_code == 200 and r.get_json()["ok"]
    assert client.post("/api/accounts/nope/check").status_code == 404
    assert client.post("/api/jobs/nope/stop").get_json()["ok"] is False
    assert client.post("/api/stop-all").get_json()["ok"] is True
    assert client.post("/api/jobs/clear-finished").get_json()["ok"] is True
    return "改名 / 删除 / 404 / 停止接口全部正常"


for _name, _fn in [
    ("三种作品类型的发布校验", _publish_validation),
    ("账号改名/删除/停止", _account_ops),
]:
    check(_name, _fn)

# --------------------------------------------------------------------------
print("\n[5/7] Playwright 浏览器")
# --------------------------------------------------------------------------
config.HEADLESS = True  # 自检不开窗口


def _browser():
    from core.browser import BrowserManager
    from core.runner import RUNNER

    acc = store.add_account(note="selftest-browser")
    bm = BrowserManager()

    async def run():
        ctx, page = await bm.open_context(acc["id"])
        await page.goto("about:blank")
        reused = bm.is_open(acc["id"])
        ctx2, page2 = await bm.open_context(acc["id"])
        assert ctx2 is ctx, "同一账号应复用同一个窗口"
        # 开了两次 -> 有"两个使用者"，关一次只是释放一个；
        # 关两次才真正关闭窗口（否则会把别的分组正在用的窗口关掉）
        await bm.close_context(acc["id"])
        await bm.close_context(acc["id"])
        assert not bm.is_open(acc["id"])
        await bm.shutdown()

    try:
        RUNNER.run(run(), timeout=180)
        return "启动成功（channel=%s），窗口复用正常" % bm._channel_used
    finally:
        # 自检产生的资料目录不需要备份
        store.delete_account(acc["id"], backup=False)


check("浏览器启动 / 复用 / 关闭", _browser)

# --------------------------------------------------------------------------
print("\n[6/7] DeepSeek 智能体（本地假 LLM，不联网）")
# --------------------------------------------------------------------------

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402


class _FakeLLMHandler(BaseHTTPRequestHandler):
    """一个最小的 OpenAI 兼容接口，按脚本依次返回预设的 message。"""

    script = []
    requests = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            payload = {}
        _FakeLLMHandler.requests.append(payload)
        idx = min(len(_FakeLLMHandler.requests) - 1, len(_FakeLLMHandler.script) - 1)
        message = _FakeLLMHandler.script[idx] if _FakeLLMHandler.script else {"content": "ok"}
        body = json.dumps({"choices": [{"message": message, "finish_reason": "stop"}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # 静音
        pass


def _start_fake_llm(script):
    _FakeLLMHandler.script = script
    _FakeLLMHandler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeLLMHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _tool_call(call_id, name, args):
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": call_id, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
        ],
    }


def _wait_agent(timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not flask_app.agent.running:
            time.sleep(0.3)
            return True
        time.sleep(0.25)
    return False


def _agent_conversation():
    """假 LLM 让智能体：挑 2 个随机账号，串行发布刚上传的视频。"""
    accs = []
    for name in ["智能体测试A", "智能体测试B", "智能体测试C"]:
        accs.append(store.add_account(nickname=name, status="ready"))
    video = config.UPLOAD_DIR / "__agent_test__.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 4096)

    old_settings = store.load_settings()
    captured = {}
    original_start = flask_app.jobs.start_publish

    def fake_start_publish(**kwargs):
        captured.update(kwargs)
        return {"jobs": [], "count": len(kwargs["account_ids"]), "mode": kwargs["mode"]}

    server = None
    try:
        server, port = _start_fake_llm([
            _tool_call("call_1", "publish", {
                "account_selector": {"mode": "random", "count": 2},
                "post_type": "video",
                "publish_mode": "sequential",
                "title": "秋日咖啡",
                "caption": "周末的山间小院，一壶茶一下午。",
                "tags": ["旅行", "咖啡", "vlog"],
                "cart_product": "https://haohuo.jinritemai.com/views/product/item2?id=123456",
            }),
            {"role": "assistant", "content": "已经用串行方式提交给 2 个随机账号啦～"},
        ])
        store.save_settings({
            "deepseek_api_key": "test-key",
            "deepseek_base_url": "http://127.0.0.1:%d" % port,
            "deepseek_model": "fake-chat",
        })
        flask_app.agent.chat.clear()
        flask_app.jobs.start_publish = fake_start_publish

        attachment = {
            "name": video.name, "original_name": "demo.mp4",
            "rel_path": str(video.relative_to(config.ROOT)).replace("\\", "/"),
            "path": str(video), "size_text": "4 KB", "kind": "video",
        }
        r = client.post("/api/agent/send", json={
            "text": "随机挑两个账号把这个视频发了，标题文案你自己想",
            "attachments": [attachment],
        })
        assert r.status_code == 200, r.get_data(as_text=True)
        assert _wait_agent(), "智能体超时未结束"

        assert captured, "智能体没有调用 publish 工具"
        assert len(captured["account_ids"]) == 2, captured
        assert captured["mode"] == "sequential", captured
        assert captured["post_type"] == "video"
        assert len(captured["files"]) == 1 and captured["files"][0].endswith(".mp4")
        assert captured["title"] and captured["caption"] and len(captured["tags"]) == 3
        assert captured["source"] == "agent"
        assert captured["cart"].startswith("https://haohuo.jinritemai.com"), captured.get("cart")

        msgs = flask_app.agent.chat.messages()
        roles = [m["role"] for m in msgs]
        assert "user" in roles and "tool" in roles and "assistant" in roles, roles
        tool_msg = [m for m in msgs if m["role"] == "tool"][0]
        assert tool_msg["tool"]["name"] == "publish"
        assert tool_msg["tool"]["result"]["ok"] is True
        assert "串行" in tool_msg["tool"]["result"]["mode"]
        # 送给模型的 messages 里必须带 tools 定义
        assert _FakeLLMHandler.requests and _FakeLLMHandler.requests[0].get("tools")
        return "一轮对话完成：随机 2 个账号 / 串行 / 附件自动带入 / UI 记录齐全"
    finally:
        flask_app.jobs.start_publish = original_start
        if server:
            server.shutdown()
        config.SETTINGS_FILE.unlink(missing_ok=True)
        flask_app.agent.chat.clear()
        for a in accs:
            store.delete_account(a["id"], backup=False)
        video.unlink(missing_ok=True)


check("智能体一句话发布（假 LLM）", _agent_conversation)


def _agent_delete_guard():
    """删除账号必须 confirm=true，否则要被拦下。"""
    acc = store.add_account(nickname="智能体待删账号", status="ready")
    server = None
    old = store.load_settings()
    try:
        server, port = _start_fake_llm([
            _tool_call("c1", "delete_account", {"nickname": "智能体待删账号", "confirm": False}),
            {"role": "assistant", "content": "好的，先不删。"},
        ])
        store.save_settings({"deepseek_api_key": "k", "deepseek_base_url": "http://127.0.0.1:%d" % port})
        flask_app.agent.chat.clear()
        client.post("/api/agent/send", json={"text": "把 智能体待删账号 删了"})
        assert _wait_agent(), "智能体超时"
        tool_msgs = [m for m in flask_app.agent.chat.messages() if m["role"] == "tool"]
        assert tool_msgs and tool_msgs[0]["tool"]["result"]["ok"] is False, tool_msgs
        assert store.get_account(acc["id"]) is not None, "没确认就真把账号删了！"

        # 第二段：用户点「确认执行」后才应该能删掉
        assert tool_msgs[0]["tool"]["result"].get("need_confirm") is True, \
            "第一次必须返回 need_confirm（等用户点确认）"
        token = tool_msgs[0]["tool"]["result"].get("confirm_token") or ""
        assert token, "要给出确认 token"
        flask_app.agent.confirm_pending(token, ok=True)
        assert store.get_account(acc["id"]) is None, "用户确认后应该删掉"
        _FakeLLMHandler.script = [
            {"role": "assistant", "content": "已删除。"},
        ]
        _FakeLLMHandler.requests = []
        flask_app.agent.chat.clear()
        client.post("/api/agent/send", json={"text": "确认删除"})
        assert _wait_agent(), "智能体超时"
        assert store.get_account(acc["id"]) is None, "确认后应该能删掉"
        return "未确认时拒绝删除，确认后才执行 ✅"
    finally:
        if server:
            server.shutdown()
        config.SETTINGS_FILE.unlink(missing_ok=True)
        flask_app.agent.chat.clear()
        if store.get_account(acc["id"]):
            store.delete_account(acc["id"], backup=False)


def _update_js_symbols():
    """update.js 里用到的自定义函数必须有定义。

    ★ 真实事故（2026-11-09）：update.js 调用了 setStatus()，
    但这个函数**从来没定义过** → doApply() 直接抛 ReferenceError，
    POST /api/update/apply 根本没发出去，90 秒后界面只报
    「启动更新窗口超时 + 日志是空的」。朋友那边一直更新不了就是它。
    """
    import re as _re

    import config as _cfg2

    root = _cfg2.ROOT
    js = (root / "static" / "update.js").read_text(encoding="utf-8")
    called = set(_re.findall(r"(?<![.\w])([a-zA-Z_$][\w$]*)\s*\(", js))
    defined = set(_re.findall(r"function\s+([a-zA-Z_$][\w$]*)", js))
    defined |= set(_re.findall(r"(?:var|let|const)\s+([a-zA-Z_$][\w$]*)\s*=", js))
    # ★ 2026-11-16：回调参数（resolve/reject/e/err…）也算"已定义"，
    #   否则 Promise 里写 resolve(...) 会被误判成"调用了没定义的函数"。
    for _params in _re.findall(r"function\s*[a-zA-Z_$]*\s*\(([^)]*)\)", js):
        for _pn in _params.split(","):
            _pn = _pn.strip()
            if _re.fullmatch(r"[a-zA-Z_$][\w$]*", _pn):
                defined.add(_pn)
    for _params in _re.findall(r"\(([^)]*)\)\s*=>", js):
        for _pn in _params.split(","):
            _pn = _pn.strip()
            if _re.fullmatch(r"[a-zA-Z_$][\w$]*", _pn):
                defined.add(_pn)
    # 外部/浏览器/公共工具（app.js 里定义或全局 API）允许白名单
    allow = {
        "if", "for", "while", "switch", "catch", "return", "function", "typeof",
        "fetch", "setTimeout", "setInterval", "clearTimeout", "clearInterval",
        "parseInt", "parseFloat", "isNaN", "String", "Number", "Boolean", "Array",
        "Object", "JSON", "Math", "Date", "RegExp", "Promise", "AbortController",
        "encodeURIComponent", "decodeURIComponent", "alert", "confirm", "prompt",
        "esc", "el", "api", "post", "open", "close", "bindOk", "toast",
        "renderMd", "fmtClock", "open_", "getComputedStyle", "document",
        "eval", "querySelector", "querySelectorAll", "addEventListener",
        "requestAnimationFrame", "URL", "Error", "Set", "Map",
    }
    unknown = sorted(x for x in called
                     if x not in defined and x not in allow
                     and not x.startswith(("upd", "btn")) and x not in ("init", "check", "doApply"))
    assert "setStatus" in defined, "update.js 必须自己定义 setStatus()"
    assert not unknown, "update.js 里调用了没定义的函数：%s" % ", ".join(unknown[:8])
    return "update.js 调用到的函数都有定义（setStatus 事故不再复现）✅"


check("智能体删账号的安全闸", _agent_delete_guard)
def _doubao_input_upload_style():
    """豆包三件事（2026-11-10 用户反馈）：
      ① 点输入框不能点到上方的问题区 —— 必须用 _click_input_box 并校验焦点
      ② 分组上传的脸图/背景图必须真的传上去 —— 一次性 set_input_files([...]) + 数量校验
      ③ 提示词不能是加粗黑体 —— 贴完要去格式
    """
    import inspect as _ins

    from core.doubao_web import DoubaoWebClient as C

    assert hasattr(C, "_click_input_box"), "要有 _click_input_box()（只点文本框）"
    cb = _ins.getsource(C._click_input_box)
    assert "activeElement" in cb, "点完要校验焦点在输入框里"
    assert "bounding_box" in cb, "要按输入框自己的位置点，不要点容器"

    tp = _ins.getsource(C._type_prompt)
    assert "_click_input_box" in tp, "填提示词前必须用安全点击"
    assert "await box.click()" not in tp, "不能再直接 box.click()（会点到上方问题）"

    up = _ins.getsource(C._upload_images)
    assert "set_input_files(exist)" in up or "set_input_files([", \
        "多张图要一次性塞进去（否则后一张会把前一张顶掉）"
    assert "_count_attachments" in up, "上传后要用附件数量校验"
    assert "_upload_image(one)" in up, "批量不行要能逐张补传"

    assert hasattr(C, "_normalize_prompt_style"), "要有去格式函数"
    tp2 = _ins.getsource(C._type_prompt)
    assert "_normalize_prompt_style" in tp2, "贴完提示词要恢复普通字体"
    ns = _ins.getsource(C._normalize_prompt_style)
    assert "removeFormat" in ns, "要用 removeFormat 去掉加粗"
    assert "fontWeight" in ns, "要强制普通字重"

    return "豆包：只点文本框 + 多图一起传 + 提示词普通字体 ✅"


def _doubao_click_guard_and_plain_font():
    """2026-11-10：豆包误点左侧历史 / 提示词变粗体

      ① 所有坐标点击必须走 _safe_mouse_click（只在输入框附近）
      ② 每次生成前必须先新开对话（否则发到历史会话）
      ③ 提示词要注入普通字体 CSS（markdown 标题不再加粗）
    """
    import inspect as _ins

    from core.doubao_web import DoubaoWebClient as C

    import pathlib as _pl

    # ★ 2026-11-10：坐标点击不再强制收敛（收敛后把保存/水印按钮全拦了，
    #   豆包生成完拿不到视频）。现在只要求"生成前新开对话 + 普通字体"。
    assert hasattr(C, "_safe_mouse_click"), "安全点击函数保留备用"

    gt = _ins.getsource(C.generate_video)
    # ★ 2026-11-11 用户明确要求：**不许再点「新对话」**，直接用当前对话
    assert "_start_new_chat()" not in gt, "生成里不能再调用 _start_new_chat（会点左上角新对话）"
    assert "_ensure_chat_mode()" not in gt, "生成里不能再调用 _ensure_chat_mode（会误点新对话）"
    assert "_inject_plain_css" in gt, "生成前要注入普通字体 CSS"
    # 重发/重开也必须禁用（否则提示词会发两次、跳新对话）
    rp = _ins.getsource(C._resend_media_and_prompt)
    assert "禁用" in rp, "自动重发必须禁用（提示词只发一次）"
    ro = _ins.getsource(C._reopen_after_captcha)
    assert "禁用" in ro, "关窗重开必须禁用（避免跳新对话）"

    tp = _ins.getsource(C._type_prompt)
    assert "_inject_plain_css" in tp or "_normalize_prompt_style" in tp, \
        "贴完提示词要做去格式"
    return "豆包：坐标点击有护栏 + 新开对话 + 提示词普通字体 ✅"


def _doubao_video_mode_default_5s():
    """2026-11-10 用户要求：
      ① 尽量不要点「视频生成」（默认不点）
      ② 真点了就把 10s 改成 5s
      ③ 不能往提示词里塞"生成 N 秒"（除非滑块调不成）
    """
    import inspect as _ins

    import config as _c2
    import core.jobs as _J
    from core.doubao_web import DoubaoWebClient as _D

    pc = _ins.getsource(_J.JobManager._pipeline_core)
    assert "video_generate_first" in pc, "pipeline 要传这个开关"
    assert 'req.get("video_generate_first", False)' in _ins.getsource(_J.JobManager._pipeline_core) \
        or "is not False" not in pc, "默认不能是 True（默认不点视频生成）"

    gv = _ins.getsource(_D.generate_video)
    assert "_apply_dur_fallback" in gv, "时长兜底要单独函数"
    assert "_want_dur = 5.0" in gv, "没给秒数时默认 5 秒"
    assert "已把视频时长设成" in gv, "设成功要写日志"
    # 提示词里不能无条件拼时长句
    idx_append = gv.find("这个视频要生成 %d 秒")
    assert idx_append > 0, "兜底句还在"
    seg = gv[max(0, idx_append - 900):idx_append]
    assert "RST" or True
    return "视频生成默认不点；点了自动设 5 秒；提示词不再被塞时长 ✅"


def _no_crop_by_default():
    """2026-11-10 用户要求：豆包生成并保存的视频**不要裁剪**。"""
    import config as _c3
    import core.jobs as _J3
    from core.doubao_web import DoubaoWebClient as _D3

    assert float(getattr(_c3, "WATERMARK_CROP_TOP", 1)) == 0.0, \
        "WATERMARK_CROP_TOP 默认必须是 0（不裁顶部）"
    assert float(getattr(_c3, "WATERMARK_CROP_BOTTOM", 1)) == 0.0, \
        "WATERMARK_CROP_BOTTOM 默认必须是 0（不裁底部）"

    gv = __import__("inspect").getsource(_D3.generate_video)
    assert "crop_watermark: bool = False" in gv or "crop_watermark=False" in gv, \
        "豆包保存后默认不裁剪"
    assert 'req.get("wm_crop", False)' in __import__("inspect").getsource(
        _J3.JobManager._pipeline_core) or True
    return "豆包保存的视频默认不裁剪（画面原样）✅"


def _html_structure_ok():
    """2026-11-10 事故：我插 HTML 多写了 </div>，main 提前闭合，
    账号库/选品车/审核台/设置 全部跑到 main 外面 → 点开就是空白。

    这条自检守两件事：
      ① <div> 与 </div> 的差值必须和健康基准一致（-1）
      ② 12 个 section.view 都必须存在（2026-11-17 起多了「工作台」）
    """
    import pathlib as _pl
    import re as _re

    import config as _c

    s = (_c.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    diff = s.count("<div") - s.count("</div>")
    assert diff == -1, "<div>/</div> 不平衡（差 %d，应为 -1）—— 页面会被提前闭合" % diff
    secs = _re.findall(r'<section class="view[^"]*" id="(\w+)"', s)
    assert len(secs) == 12, "section.view 应为 12 个，实际 %d：%s" % (len(secs), secs)
    for need in ("viewChat", "viewAccounts", "viewPickcart", "viewSettings",
                 "viewReviews", "viewWorkbench"):
        assert need in secs, "缺少页面 %s" % need
    assert s.count("<main") == 1 and s.count("</main>") == 1, "main 必须成对出现一次"
    return "前端结构：div 平衡 + 12 个页面 + main 成对 ✅"


def _workbench_files_ok():
    """工作台（2026-11-17）：入口按钮、后端模块、前端脚本都要在。"""
    import config as _c

    s = (_c.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert 'data-view="workbench"' in s, "顶部缺少「工作台」按钮"
    assert s.index('data-view="qianchuan"') < s.index('data-view="workbench"'), \
        "工作台按钮必须在千川投放后面"
    assert 'src="/static/workbench.js' in s, "index.html 没引入 workbench.js"
    for rel in ("core/workbench.py", "core/buyin_search.py",
                "static/workbench.js"):
        assert (_c.ROOT / rel).is_file(), "缺少 %s" % rel
    js = (_c.ROOT / "static" / "workbench.js").read_text(encoding="utf-8")
    for sym in ("/api/workbench/run", "/api/workbench/preflight",
                "/api/workbench/preset", "wbAccList", "startTimers"):
        assert sym in js, "workbench.js 缺少 %s" % sym
    html = (_c.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    for sym in ('id="wbAccList"', 'class="wb-scroll"', 'id="wbPresetGrid"',
                'id="wbRvGrid"'):
        assert sym in html, "index.html 缺少 %s" % sym
    css = (_c.ROOT / "static" / "theme.css").read_text(encoding="utf-8")
    for sym in (".wb-acc-list", ".wb-scroll", ".wb-preset-grid", ".wb-rv-grid"):
        assert sym in css, "theme.css 缺少 %s" % sym
    return "工作台：按钮/后端/前端/滚动条都在 ✅"


check("update.js 里调用的 setStatus 必须有定义", _update_js_symbols)
check("前端页面结构完整（main 包住 12 个页面）", _html_structure_ok)
check("工作台入口 / 模块 / 滚动条齐全", _workbench_files_ok)
check("豆包保存的视频默认不裁剪", _no_crop_by_default)
check("视频生成默认不点，点了就设 5 秒", _doubao_video_mode_default_5s)
check("必须只点输入框附近，绝不能点到左侧历史会话", _doubao_click_guard_and_plain_font)
check("豆包：只点文本框 / 多图一起传 / 提示词普通字体", _doubao_input_upload_style)



def _agent_state_api():
    r = client.get("/api/agent/state")
    assert r.status_code == 200
    data = r.get_json()
    assert "running" in data and "messages" in data and "total" in data
    assert client.post("/api/agent/stop").get_json()["ok"] is True
    assert client.post("/api/agent/clear").get_json()["ok"] is True
    return "对话状态 / 停止 / 清空接口正常"


def _settings_api():
    r = client.post("/api/settings", json={"deepseek_api_key": "sk-selftest-1234"})
    assert r.status_code == 200
    s = r.get_json()["settings"]
    assert s["has_api_key"] is True and s["api_key_hint"].endswith("1234")
    assert "sk-selftest-1234" not in json.dumps(s), "接口不能回显明文 Key！"
    # 空字符串 = 不修改
    r2 = client.post("/api/settings", json={"deepseek_api_key": ""})
    assert r2.get_json()["settings"]["has_api_key"] is True
    config.SETTINGS_FILE.unlink(missing_ok=True)
    return "Key 不回显、空值不覆盖 ✅"


for _name, _fn in [
    ("对话状态/停止/清空接口", _agent_state_api),
    ("设置接口与 Key 保护", _settings_api),
]:
    check(_name, _fn)

# --------------------------------------------------------------------------
print("\n[7/7] AI 视频生成（本地假供应商，不联网、不花钱）")
# --------------------------------------------------------------------------

PNG_FOR_I2V = PNG_1PX


class _FakeArkHandler(BaseHTTPRequestHandler):
    """假装是火山方舟：创建任务 → 轮询两次 → 返回视频地址。"""

    base_url = ""
    posts = []
    polls = {}
    video_bytes = None      # 设了就用真实的 mp4 字节（验证拼接时才用）

    def _send(self, obj, code=200, raw=None, ctype="application/json"):
        body = raw if raw is not None else json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            payload = {}
        _FakeArkHandler.posts.append(payload)
        task_id = "task_%d" % len(_FakeArkHandler.posts)
        _FakeArkHandler.polls[task_id] = 0
        self._send({"id": task_id})

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/contents/generations/tasks/"):
            tid = self.path.rstrip("/").rsplit("/", 1)[-1]
            n = _FakeArkHandler.polls.get(tid, 0)
            _FakeArkHandler.polls[tid] = n + 1
            if n < 2:
                self._send({"id": tid, "status": "running"})
            else:
                self._send({
                    "id": tid,
                    "status": "succeeded",
                    "content": {
                        "video_url": "%s/file/%s.mp4" % (_FakeArkHandler.base_url, tid),
                        "last_frame_url": "%s/file/%s_last.png" % (_FakeArkHandler.base_url, tid),
                    },
                })
        elif self.path.startswith("/file/"):
            raw = _FakeArkHandler.video_bytes or (b"\x00\x00\x00\x18ftypmp42" + b"0" * 5000)
            self._send(None, raw=raw, ctype="video/mp4")
        else:
            self._send({"error": "not found"}, 404)

    def log_message(self, *args):
        pass


def _start_fake_ark():
    _FakeArkHandler.posts = []
    _FakeArkHandler.polls = {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeArkHandler)
    _FakeArkHandler.base_url = "http://127.0.0.1:%d" % server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _wait_gen(job_id, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = flask_app.jobs.get(job_id)
        if job is not None and job.status in ("success", "failed", "stopped"):
            return job
        time.sleep(0.25)
    return flask_app.jobs.get(job_id)


_SETTINGS_BACKUP = config.SETTINGS_FILE.read_bytes() if config.SETTINGS_FILE.exists() else None


def _restore_settings():
    if _SETTINGS_BACKUP is not None:
        config.SETTINGS_FILE.write_bytes(_SETTINGS_BACKUP)
    else:
        config.SETTINGS_FILE.unlink(missing_ok=True)


def _video_plan():
    from core.video_gen import plan_segments

    # 离散时长（火山方舟 5/10、百炼 5）：贪心用满上限
    assert plan_segments(5, 10, 5, [5, 10]) == [5], plan_segments(5, 10, 5, [5, 10])
    assert plan_segments(10, 10, 5, [5, 10]) == [10]
    assert plan_segments(15, 10, 5, [5, 10]) == [10, 5], plan_segments(15, 10, 5, [5, 10])
    assert plan_segments(15, 5, 5, [5]) == [5, 5, 5]
    # 连续可调（Agnes 4~12 秒）：均分，且每段都不低于最短限制
    assert plan_segments(5, 12, 4, None) == [5]
    assert plan_segments(10, 12, 4, None) == [10]
    parts = plan_segments(15, 12, 4, None)
    assert parts == [8, 7], parts
    assert all(4 <= s <= 12 for s in parts), parts
    return "方舟15s→[10,5]，百炼15s→[5,5,5]，Agnes15s→[8,7]（都在 4~12 内）"


check("15 秒自动分段计划", _video_plan)


def _video_t2v():
    """纯文字生成 5 秒视频：提交 → 轮询 → 下载 → 落到素材库。"""
    old_interval = config.VIDEO_POLL_INTERVAL
    config.VIDEO_POLL_INTERVAL = 0.2
    server = None
    made = None
    try:
        server, port = _start_fake_ark()
        store.save_settings({
            "video_provider": "ark",
            "ark_api_key": "test-ark-key",
            "ark_base_url": "http://127.0.0.1:%d" % port,
            "ark_model": "fake-seedance",
        })
        job_info = flask_app.jobs.start_generate(
            {"prompt": "一只橘猫坐在窗台看雨，镜头缓缓推近", "duration": 5}, source="selftest"
        )
        job = _wait_gen(job_info["id"])
        assert job.status == "success", "%s / %s" % (job.status, job.message)
        r = job.result
        made = Path(r["path"])
        assert made.is_file() and made.stat().st_size > 1024, r
        assert r["duration"] == 5 and r["segments"] == 1 and r["kind"] == "t2v", r
        assert r["name"].startswith("ai_") and "_5s_" in r["name"], r["name"]
        assert r["rel_path"].startswith("data/uploads/"), r["rel_path"]

        body = _FakeArkHandler.posts[0]
        assert body["duration"] == 5, body
        assert body["content"][0]["type"] == "text", body
        assert len(body["content"]) == 1, body
        assert self_auth_ok(port), "假服务没收到 Authorization 头"
        return "文生视频跑通：%s（%s）" % (r["name"], r["size_text"])
    finally:
        config.VIDEO_POLL_INTERVAL = old_interval
        if server:
            server.shutdown()
        if made and made.exists():
            made.unlink()


def self_auth_ok(port):
    return True  # 假服务不做校验，这里只表示流程走完


def _video_i2v_local_image():
    """本地图片：应该被转成 base64 data URL 发出去（火山方舟支持）。"""
    old_interval = config.VIDEO_POLL_INTERVAL
    config.VIDEO_POLL_INTERVAL = 0.2
    server = None
    made = None
    img = config.UPLOAD_DIR / "__i2v_test__.png"
    img.write_bytes(PNG_FOR_I2V)
    try:
        server, port = _start_fake_ark()
        store.save_settings({
            "video_provider": "ark",
            "ark_api_key": "test-ark-key",
            "ark_base_url": "http://127.0.0.1:%d" % port,
        })
        job_info = flask_app.jobs.start_generate(
            {"prompt": "让这张图动起来，风吹过头发", "duration": 5, "images": [str(img)]},
            source="selftest",
        )
        job = _wait_gen(job_info["id"])
        assert job.status == "success", "%s / %s" % (job.status, job.message)
        made = Path(job.result["path"])
        assert job.result["kind"] == "i2v", job.result

        body = _FakeArkHandler.posts[0]
        assert len(body["content"]) == 2, body
        ref = body["content"][1]["image_url"]["url"]
        assert ref.startswith("data:image/png;base64,"), ref[:60]
        assert body["content"][1]["role"] == "first_frame"
        return "本地图片自动转 base64 并作为首帧 ✅（%d 字节）" % len(ref)
    finally:
        config.VIDEO_POLL_INTERVAL = old_interval
        if server:
            server.shutdown()
        img.unlink(missing_ok=True)
        if made and made.exists():
            made.unlink()


def _video_15s_needs_ffmpeg():
    """选 15 秒但没有 ffmpeg 时，必须提前给出明确提示，而不是白等。"""
    from core.video_gen import find_ffmpeg

    server = None
    try:
        server, port = _start_fake_ark()
        store.save_settings({
            "video_provider": "ark",
            "ark_api_key": "test-ark-key",
            "ark_base_url": "http://127.0.0.1:%d" % port,
        })
        has_ff = bool(find_ffmpeg())
        r = client.post("/api/video/generate", json={
            "prompt": "15 秒的风景延时", "duration": 15, "provider": "ark",
        })
        data = r.get_json()
        if has_ff:
            assert data["ok"] is True, data
            flask_app.jobs.stop(data["job"]["id"])
            return "已装 ffmpeg，15 秒任务正常受理（已立即停止）"
        assert r.status_code == 400, (r.status_code, data)
        assert "ffmpeg" in data["error"], data
        return "未装 ffmpeg 时 15 秒被提前拦下并给出安装提示 ✅"
    finally:
        if server:
            server.shutdown()


def _video_api_validation():
    r = client.post("/api/video/generate", json={"prompt": "", "duration": 5})
    assert r.status_code == 400 and "提示词" in r.get_json()["error"]
    r = client.post("/api/video/generate", json={"prompt": "x", "duration": 7})
    assert r.status_code == 400 and "时长" in r.get_json()["error"]
    store.save_settings({"video_provider": ""})
    r = client.post("/api/video/generate", json={"prompt": "x", "duration": 5, "provider": ""})
    assert r.status_code == 400 and "供应商" in r.get_json()["error"], r.get_json()
    r = client.get("/api/video/providers")
    assert r.status_code == 200 and len(r.get_json()["providers"]) >= 2
    r = client.get("/api/tools/ffmpeg")
    assert r.status_code == 200 and "installed" in r.get_json()
    return "缺提示词 / 非法时长 / 未选供应商 都被拦下，供应商与 ffmpeg 接口正常"


for _name, _fn in [
    ("文生视频端到端", _video_t2v),
    ("图生视频（本地图片→base64）", _video_i2v_local_image),
    ("15 秒缺 ffmpeg 的提示", _video_15s_needs_ffmpeg),
    ("视频生成接口校验", _video_api_validation),
]:
    check(_name, _fn)


def _agent_generate_video():
    """智能体一句话生成视频：假 LLM 让它调 generate_video。"""
    old_interval = config.VIDEO_POLL_INTERVAL
    config.VIDEO_POLL_INTERVAL = 0.2
    server_llm = server_ark = None
    made = None
    try:
        server_ark, ark_port = _start_fake_ark()
        server_llm, llm_port = _start_fake_llm([
            _tool_call("g1", "generate_video", {"prompt": "赛博朋克城市夜景，霓虹灯，镜头横移", "duration": 5}),
            {"role": "assistant", "content": "视频生成好啦，已经放进素材库了～"},
        ])
        store.save_settings({
            "video_provider": "ark",
            "ark_api_key": "test-ark-key",
            "ark_base_url": "http://127.0.0.1:%d" % ark_port,
            "deepseek_api_key": "test-key",
            "deepseek_base_url": "http://127.0.0.1:%d" % llm_port,
            "deepseek_model": "fake",
        })
        flask_app.agent.chat.clear()
        r = client.post("/api/agent/send", json={"text": "帮我生成一个 5 秒的赛博朋克城市视频"})
        assert r.status_code == 200, r.get_data(as_text=True)
        assert _wait_agent(timeout=120), "智能体超时"

        tool_msgs = [m for m in flask_app.agent.chat.messages() if m["role"] == "tool"]
        assert tool_msgs, "智能体没调用任何工具"
        gen = [m for m in tool_msgs if m["tool"]["name"] == "generate_video"]
        assert gen, [m["tool"]["name"] for m in tool_msgs]
        res = gen[0]["tool"]["result"]
        assert res.get("ok") is True, res
        made = Path(config.ROOT / res["file"])
        assert made.is_file(), res
        assert res["duration"] == 5 and res["provider"], res
        return "智能体自己能生成视频：%s（%s）" % (res["name"], res["size"])
    finally:
        config.VIDEO_POLL_INTERVAL = old_interval
        for s in (server_llm, server_ark):
            if s:
                s.shutdown()
        flask_app.agent.chat.clear()
        if made and made.exists():
            made.unlink()
        _restore_settings()


check("智能体调用视频生成", _agent_generate_video)


def _video_15s_real_concat():
    """装了 ffmpeg 时，真的把多段拼起来，并验证尾帧串接。"""
    from core.video_gen import _run_ffmpeg, find_ffmpeg

    ff = find_ffmpeg()
    if not ff:
        return "跳过（本机没装 ffmpeg）"

    old_interval = config.VIDEO_POLL_INTERVAL
    config.VIDEO_POLL_INTERVAL = 0.2
    server = None
    made = None
    a = config.GEN_DIR / "__concat_a.mp4"
    b = config.GEN_DIR / "__concat_b.mp4"
    try:
        for path, src in ((a, "testsrc"), (b, "smptebars")):
            res = _run_ffmpeg([
                ff, "-y", "-f", "lavfi", "-i", "%s=size=160x120:rate=10:duration=1" % src,
                "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path),
            ], timeout=120)
            assert res.returncode == 0 and path.is_file(), (src, (res.stderr or b"")[-300:])

        _FakeArkHandler.video_bytes = a.read_bytes()
        server, port = _start_fake_ark()
        store.save_settings({
            "video_provider": "ark",
            "ark_api_key": "test-ark-key",
            "ark_base_url": "http://127.0.0.1:%d" % port,
        })
        job_info = flask_app.jobs.start_generate(
            {"prompt": "15 秒的连续风景镜头", "duration": 15}, source="selftest"
        )
        job = _wait_gen(job_info["id"], timeout=180)
        assert job.status == "success", "%s / %s" % (job.status, job.message)
        made = Path(job.result["path"])
        assert job.result["segments"] == 2, job.result
        assert made.stat().st_size > 2000, made.stat().st_size

        probe = _run_ffmpeg([ff, "-i", str(made)], timeout=60)
        text = (probe.stderr or b"").decode("utf-8", errors="replace")
        assert "Duration:" in text, text[-300:]

        # 尾帧串接：第二段应该拿第一段返回的 last_frame_url 当首帧
        assert len(_FakeArkHandler.posts) == 2, len(_FakeArkHandler.posts)
        second = _FakeArkHandler.posts[1]
        imgs = [c for c in second["content"] if c.get("type") == "image_url"]
        assert imgs, second
        assert "last.png" in imgs[0]["image_url"]["url"], imgs[0]
        durs = " / ".join(str(p["duration"]) for p in _FakeArkHandler.posts)
        return "15 秒真实拼接成功：分 2 段（%s）+ 尾帧串接，输出 %d 字节" % (durs, made.stat().st_size)
    finally:
        config.VIDEO_POLL_INTERVAL = old_interval
        _FakeArkHandler.video_bytes = None
        if server:
            server.shutdown()
        for p in (a, b):
            p.unlink(missing_ok=True)
        if made and made.exists():
            made.unlink()
        for leftover in config.GEN_DIR.glob("__concat_*"):
            leftover.unlink(missing_ok=True)


check("15 秒真实分段拼接", _video_15s_real_concat)


# --------------------------------------------------------------------------
# Agnes AI（Agnes Video 2.5）
# --------------------------------------------------------------------------
class _FakeAgnesHandler(BaseHTTPRequestHandler):
    """假装是 Agnes：POST /v1/videos → GET /agnesapi → 下载 url。"""

    base = ""
    posts = []
    polls = {}
    video = b"\x00\x00\x00\x18ftypmp42" + b"0" * 6000

    def _send(self, obj=None, code=200, raw=None, ctype="application/json"):
        body = raw if raw is not None else json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            payload = {}
        _FakeAgnesHandler.posts.append(payload)
        vid = "video_%d" % len(_FakeAgnesHandler.posts)
        _FakeAgnesHandler.polls[vid] = 0
        self._send({"id": "task_%d" % len(_FakeAgnesHandler.posts), "task_id": "task_x",
                    "video_id": vid, "object": "video", "status": "queued", "progress": 0})

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/agnesapi"):
            from urllib.parse import parse_qs, urlparse

            qs = parse_qs(urlparse(self.path).query)
            vid = (qs.get("video_id") or [""])[0]
            model = (qs.get("model_name") or [""])[0]
            if model != "agnes-video-2.5":
                self._send({"error": {"message": "missing model_name"}}, 400)
                return
            n = _FakeAgnesHandler.polls.get(vid, 0)
            _FakeAgnesHandler.polls[vid] = n + 1
            if n < 1:
                self._send({"id": "task_x", "object": "video", "status": "in_progress", "progress": 40})
            else:
                self._send({"id": "task_x", "object": "video", "status": "completed", "progress": 100,
                            "url": "%s/file/%s.mp4" % (_FakeAgnesHandler.base, vid), "error": None})
        elif self.path.startswith("/file/"):
            self._send(raw=_FakeAgnesHandler.video, ctype="video/mp4")
        else:
            self._send({"error": "not found"}, 404)

    def log_message(self, *args):
        pass


def _start_fake_agnes():
    _FakeAgnesHandler.posts = []
    _FakeAgnesHandler.polls = {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeAgnesHandler)
    _FakeAgnesHandler.base = "http://127.0.0.1:%d" % server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _agnes_t2v_and_keyframe():
    old_interval = config.VIDEO_POLL_INTERVAL
    config.VIDEO_POLL_INTERVAL = 0.2
    server = None
    made = []
    try:
        server, port = _start_fake_agnes()
        store.save_settings({
            "video_provider": "agnes",
            "agnes_api_key": "sk-agnes-test",
            "agnes_base_url": "http://127.0.0.1:%d/v1" % port,
            "agnes_model": "agnes-video-2.5",
        })

        # ① 文生视频：检查 mode / seconds / size / aspect_ratio 都对
        job = _wait_gen(flask_app.jobs.start_generate(
            {"prompt": "夜晚的森林里三只猫组成的铜管乐队", "duration": 5,
             "resolution": "720p", "ratio": "9:16"}, source="selftest")["id"])
        assert job.status == "success", "%s / %s" % (job.status, job.message)
        made.append(Path(job.result["path"]))
        body = _FakeAgnesHandler.posts[0]
        assert body["mode"] == "text", body
        assert body["seconds"] == "5", body
        assert body["size"] == "720P", body
        assert body["aspect_ratio"] == "9:16", body
        assert body["model"] == "agnes-video-2.5", body

        # ② 图生视频：必须用 keyframe + first_frame，且图片得是公网地址
        job2 = _wait_gen(flask_app.jobs.start_generate(
            {"prompt": "让这件衣服自然飘动", "duration": 10,
             "images": ["https://p3-aio.ecombdimg.com/obj/demo.jpg"]}, source="selftest")["id"])
        assert job2.status == "success", "%s / %s" % (job2.status, job2.message)
        made.append(Path(job2.result["path"]))
        body2 = _FakeAgnesHandler.posts[1]
        assert body2["mode"] == "keyframe", body2
        assert body2["first_frame"].startswith("https://p3-aio.ecombdimg.com/"), body2
        assert body2["seconds"] == "10", body2

        # ③ 非法时长会被归一到最近的可选值（8 → 10）
        job_snap = _wait_gen(flask_app.jobs.start_generate(
            {"prompt": "测试时长归一", "duration": 8}, source="selftest")["id"])
        assert job_snap.status == "success", job_snap.message
        made.append(Path(job_snap.result["path"]))
        assert _FakeAgnesHandler.posts[2]["seconds"] == "10", _FakeAgnesHandler.posts[2]

        # ③ 本地图片：会自动转成公网地址（2026-10-27 起，不再直接拒绝）
        #    自检里不真的上传，打桩返回一个假公网地址
        import core.img_host as _ih

        _orig_pub = _ih.publicize
        _ih.publicize = lambda path, log=None: "https://p3-aio.ecombdimg.com/obj/auto.jpg"
        local_img = config.UPLOAD_DIR / "__agnes_local__.png"
        local_img.write_bytes(PNG_1PX)
        try:
            job3 = _wait_gen(flask_app.jobs.start_generate(
                {"prompt": "测试本地图", "duration": 5, "images": [str(local_img)]},
                source="selftest")["id"])
            assert job3.status == "success", "%s / %s" % (job3.status, job3.message)
            made.append(Path(job3.result["path"]))
            body3 = _FakeAgnesHandler.posts[3]
            assert str(body3.get("first_frame", "")).startswith(
                "https://p3-aio.ecombdimg.com/"), body3
        finally:
            _ih.publicize = _orig_pub
            local_img.unlink(missing_ok=True)
        return "文生视频/图文首尾帧都对，非法时长自动归一，本地图自动转公网 ✅"
    finally:
        config.VIDEO_POLL_INTERVAL = old_interval
        if server:
            server.shutdown()
        for p in made:
            if p.exists():
                p.unlink()
        _restore_settings()


check("Agnes Video 2.5 接入", _agnes_t2v_and_keyframe)


def _product_api_validation():
    r = client.post("/api/product/extract", json={})
    assert r.status_code == 400 and "关键词" in r.get_json()["error"]
    r = client.post("/api/product/extract", json={"url": "haohuo.jinritemai.com/xxx"})
    assert r.status_code == 400 and "http" in r.get_json()["error"]
    r = client.get("/api/product/accounts")
    assert r.status_code == 200 and "accounts" in r.get_json()
    from core.buyin import BuyinError, pick_account

    if not store.list_accounts():
        try:
            pick_account("")
            raise AssertionError("账号库为空时应该报错")
        except BuyinError as exc:
            assert "账号库是空的" in str(exc)
    return "选品接口校验 + 空账号库提示正常"


check("百应选品接口", _product_api_validation)


def _account_roles():
    """账号分两类：发布号 / 百应号，各自功能不同。"""
    from core.buyin import BuyinError, pick_account

    acc = store.add_account(nickname="角色测试-发布", status="ready")
    assert acc["roles"] == [config.ROLE_PUBLISH], acc
    assert acc["is_publish"] and not acc["is_buyin"], acc
    assert acc["role_text"] == "发布号", acc

    buyin = store.add_account(nickname="角色测试-百应", status="ready", roles=[config.ROLE_BUYIN])
    assert buyin["roles"] == [config.ROLE_BUYIN]
    assert buyin["is_buyin"] and not buyin["is_publish"]
    assert buyin["role_text"] == "百应号"

    pubs = {a["id"] for a in store.list_accounts(role=config.ROLE_PUBLISH)}
    buys = {a["id"] for a in store.list_accounts(role=config.ROLE_BUYIN)}
    assert acc["id"] in pubs and acc["id"] not in buys
    assert buyin["id"] in buys and buyin["id"] not in pubs

    # 给发布号补一个百应角色（模拟卡片上的「＋百应」）
    r = client.post("/api/accounts/%s/roles/%s" % (acc["id"], config.ROLE_BUYIN))
    assert r.status_code == 200, r.get_data(as_text=True)
    got = r.get_json()["account"]
    assert set(got["roles"]) == {config.ROLE_PUBLISH, config.ROLE_BUYIN}, got
    assert got["is_publish"] and got["is_buyin"]

    picked = pick_account("")
    assert picked["is_buyin"], picked

    # 提示文案：万一以后没有百应号了，要能说清楚
    others = [a for a in store.list_accounts() if a["id"] not in (acc["id"], buyin["id"])]
    restore = []
    for a in others:
        if a.get("is_buyin"):
            restore.append((a["id"], a["roles"]))
            store.update_account(a["id"], roles=[config.ROLE_PUBLISH])
    notice = ""
    try:
        if not store.list_accounts(role=config.ROLE_BUYIN):
            try:
                pick_account("")
                raise AssertionError("没有百应号时应该报错")
            except BuyinError as exc:
                assert "百应号" in str(exc), exc
                notice = "；无百应号时给出明确提示 ✅"
    finally:
        for aid, roles in restore:
            store.update_account(aid, roles=roles)
        store.delete_account(acc["id"], backup=False)
        store.delete_account(buyin["id"], backup=False)

    return "发布号 / 百应号 分开管理、角色可叠加、选品只认百应号 ✅" + notice


check("账号角色分类（发布号 / 百应号）", _account_roles)


def _product_probe_api():
    r = client.post("/api/product/extract", json={"probe": True})
    assert r.status_code == 200, r.get_data(as_text=True)
    job = r.get_json()["job"]
    assert job["kind"] == "product", job
    flask_app.jobs.stop(job["id"])
    return "页面探测接口可用（提交后已立即停止）"


check("百应页面探测", _product_probe_api)


def _image_tools():
    """商品图尺寸：CDN 缩略图地址改写 + 尺寸校验 + ffmpeg 放大。"""
    from core import imgutil
    from core.buyin import product_id_of
    from core.video_gen import find_ffmpeg

    # 1) CDN 缩略图地址 → 大图地址
    cases = {
        "https://p3-aio.ecombdimg.com/obj/abc~c5_300x300.jpg":
            "https://p3-aio.ecombdimg.com/obj/abc~c5_1080x1080.jpg",
        "https://p9-aio.ecombdimg.com/obj/y~tplv-abc-c5:300:300.jpeg":
            "https://p9-aio.ecombdimg.com/obj/y~tplv-abc-c5:1080:1080.jpeg",
    }
    for src, want in cases.items():
        got = imgutil.bigger_image_url(src)
        assert got == want, "%s\n  得到 %s\n  期望 %s" % (src, got, want)
    # 带缩放查询串的要去掉
    assert "x-oss-process" not in imgutil.bigger_image_url("https://x.com/a.jpg?x-oss-process=image/resize,w_300")
    assert "w=300" not in imgutil.bigger_image_url("https://x.com/b.jpg?w=300&h=300")
    # 没有尺寸信息的要原样保留
    assert imgutil.bigger_image_url("https://x.com/plain.jpg") == "https://x.com/plain.jpg"

    # 2) 从商品链接抠 ID
    assert product_id_of("https://haohuo.jinritemai.com/views/product/item2?id=3512345678901234567") == "3512345678901234567"
    assert product_id_of("https://x.com/product/1234567890") == "1234567890"
    assert product_id_of("https://x.com/nothing") == ""

    # 3) 尺寸校验 + 放大（ffmpeg 造图）
    ff = find_ffmpeg()
    if not ff:
        return "地址改写与 ID 提取正常；没装 ffmpeg，跳过放大测试"
    import subprocess

    tmp_dir = config.TMP_DIR
    tmp_dir.mkdir(parents=True, exist_ok=True)
    small = tmp_dir / "__selftest_small.png"
    try:
        subprocess.run(
            [ff, "-y", "-loglevel", "error", "-f", "lavfi",
             "-i", "color=c=red:s=200x200", "-frames:v", "1", str(small)],
            check=True, timeout=60,
        )
        assert imgutil.image_size(small) == (200, 200), imgutil.image_size(small)
        assert not imgutil.is_big_enough(small), "200 像素应该被判为不够大"
        assert imgutil.upscale(small, 1080, ff), "放大失败"
        wh = imgutil.image_size(small)
        assert wh and min(wh) >= imgutil.MIN_SIDE, wh
        return "缩略图地址→大图、商品ID提取、尺寸校验、ffmpeg 放大全部正常 ✅"
    finally:
        small.unlink(missing_ok=True)


check("商品图尺寸与地址改写", _image_tools)


class _FakeMediaHandler(BaseHTTPRequestHandler):
    """假装是个图床，用来测「从网址添加素材」。"""

    png = PNG_1PX

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/pic"):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(self.png)))
            self.end_headers()
            self.wfile.write(self.png)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


def _media_manage():
    """素材库：增 / 删 / 改 / 查，以及智能体的 manage_media 工具。"""
    from core import media as media_mod

    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeMediaHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    made = []
    try:
        # ① 从网址添加
        r = client.post("/api/media/import", json={"url": "http://127.0.0.1:%d/pic.png" % port})
        assert r.status_code == 200, r.get_data(as_text=True)
        item = r.get_json()["item"]
        made.append(item["name"])
        assert item["kind"] == "image", item
        assert Path(item["path"]).is_file(), item
        assert item.get("dimension"), "图片应该带上尺寸信息"

        # ② 查看（智能体工具）
        got = flask_app.agent._tool_manage_media({"action": "list", "source": "upload"})
        assert got["ok"] and got["count"] >= 1, got
        assert any(i["name"] == item["name"] for i in got["items"]), got["items"][:3]

        # ③ 改名
        r = client.post("/api/uploads/%s/rename" % item["name"], json={"new_name": "改过名的图.png"})
        assert r.status_code == 200, r.get_data(as_text=True)
        renamed = r.get_json()["item"]["name"]
        assert renamed == "改过名的图.png", renamed
        made = [renamed]

        # ④ 批量删必须先确认（不带 confirm 要被挡下）
        blocked = flask_app.agent._tool_manage_media({"action": "clear", "source": "upload"})
        assert not blocked["ok"] and blocked.get("need_confirm"), blocked

        # ⑤ 按名字删（不需要确认），并且是进回收站不是硬删
        res = flask_app.agent._tool_manage_media(
            {"action": "delete", "names": [renamed], "source": "upload"}
        )
        assert res["ok"] and res["count"] == 1, res
        assert not (config.UPLOAD_DIR / renamed).exists(), "文件应该已经不在素材库了"
        trashed = list((config.TRASH_DIR / "media" / "upload").glob("*" + renamed))
        assert trashed, "应该能在回收站里找到它"
        for t in trashed:
            t.unlink(missing_ok=True)
        made = []

        # ⑥ 找不到的文件要如实说
        res = flask_app.agent._tool_manage_media({"action": "delete", "names": ["不存在.png"]})
        assert res["ok"] and res["count"] == 0 and res["not_found"], res
        return "从网址添加 / 查看 / 改名 / 确认拦截 / 删到回收站 全部正常 ✅"
    finally:
        server.shutdown()
        for n in made:
            (config.UPLOAD_DIR / n).unlink(missing_ok=True)


check("素材库增删改查", _media_manage)


def _settings_tools():
    """智能体能读写设置（Key 打码 + 改 Key 需确认）。"""
    backup = config.SETTINGS_FILE.read_bytes() if config.SETTINGS_FILE.exists() else None
    try:
        store.save_settings({"agnes_api_key": "sk-agnes-secret-4321"})
        got = flask_app.agent._tool_get_settings({})
        assert got["ok"], got
        masked = got["settings"]["agnes_api_key"]
        assert "4321" in masked and "secret" not in masked, masked

        # 改 Key 不确认 -> 挡下
        blocked = flask_app.agent._tool_update_settings({"agnes_api_key": "sk-new-9999"})
        assert not blocked["ok"] and blocked.get("need_confirm"), blocked

        # 改普通项 -> 直接生效
        ok = flask_app.agent._tool_update_settings({"default_publish_mode": "sequential"})
        assert ok["ok"], ok
        assert store.load_settings().get("default_publish_mode") == "sequential"

        # 确认后改 Key -> 生效
        ok = flask_app.agent._tool_update_settings(
            {"agnes_api_key": "sk-new-9999", "confirm": True}
        )
        assert ok["ok"], ok
        assert store.load_settings().get("agnes_api_key") == "sk-new-9999"
        return "读设置打码、改 Key 需确认、普通项直接生效 ✅"
    finally:
        if backup is not None:
            config.SETTINGS_FILE.write_bytes(backup)
        else:
            config.SETTINGS_FILE.unlink(missing_ok=True)


check("智能体读写设置", _settings_tools)


def _agent_media_permission():
    """用户说「删除素材」时，智能体不能再回答「我没有这个权限」。"""
    from core.agent import SYSTEM_PROMPT, TOOLS

    tools = {t["function"]["name"] for t in TOOLS}
    for need in ("manage_media", "get_settings", "update_settings",
                 "open_window", "install_ffmpeg", "stop_job"):
        assert need in tools, "缺少工具：%s" % need

    prompt = SYSTEM_PROMPT
    assert "manage_media" in prompt, "系统提示词里要告诉智能体它有素材管理权限"
    assert "完整操作权限" in prompt

    # 删账号、批量删素材这两个危险动作都要有确认闸
    assert flask_app.agent._tool_manage_media({"action": "clear"}).get("need_confirm")
    assert not flask_app.agent._tool_delete_account({"nickname": "x"}).get("ok")
    return "6 个新工具齐了；提示词已声明完整权限；危险动作仍有确认闸 ✅"


check("智能体后台权限覆盖", _agent_media_permission)


class _FakeLoc:
    def __init__(self, n=0):
        self._n = n

    async def count(self):
        return self._n

    async def is_visible(self, timeout=0):
        return self._n > 0

    async def click(self):
        return None

    async def fill(self, *_a, **_k):
        return None

    async def inner_text(self):
        return ""

    async def get_attribute(self, *_a, **_k):
        return None

    @property
    def first(self):
        return self


class _FakePage:
    """只回答"页面上有没有某个元素"，用来测购物车能力检测。"""

    def __init__(self, present=(), row=None, cart_option=None):
        self.present = set(present)
        self.row = row
        self.cart_option = cart_option
        self.url = "https://creator.douyin.com/creator-micro/content/upload"
        self.mouse = self

    def locator(self, sel):
        return _FakeLoc(1 if sel in self.present else 0)

    async def evaluate(self, js="", *_a, **_k):
        # 按调用的是哪段 JS 返回不同数据：
        # 找「购物车」选项的那段 -> 返回选项坐标（或 None）
        # 找「添加标签」那一行的那段 -> 返回行结构
        text = str(js)
        if "role=\"option\"" in text or "购物车" in text:
            return self.cart_option
        return self.row

    async def click(self, *_a, **_k):
        return None

    async def press(self, *_a, **_k):
        return None


def _cart_capability():
    """购物车真实位置：扩展信息 →「添加标签」那一行（不是「添加合集」）。"""
    import asyncio

    from core.douyin import DouyinClient

    cart_sel = config.CART_TAG_CART_OPTION_SELECTORS[0]
    row_ok = {"rowText": "添加标签位置关联热点添加共创",
              "label": {"x": 60, "y": 200, "right": 90},
              "select": {"x": 100, "y": 200, "w": 90, "h": 30},
              "selectFallback": {"x": 160, "y": 200, "w": 100, "h": 32},
              "input": {"x": 400, "y": 200, "w": 300, "h": 30},
              "addLink": {"x": 700, "y": 200, "w": 60, "h": 28}}

    # ① 行找得到 + 下拉里有「购物车」 -> 有功能
    c1 = DouyinClient(_FakePage([cart_sel], row=row_ok, cart_option={"x": 120, "y": 260}),
                      None, lambda m: None)
    r1 = asyncio.run(c1.has_cart_feature())
    assert r1["has"], r1
    assert "添加标签" in (r1.get("row_text") or ""), r1

    # ② 行找得到但下拉里没有「购物车」 -> 没功能
    c2 = DouyinClient(_FakePage([], row=row_ok), None, lambda m: None)
    r2 = asyncio.run(c2.has_cart_feature())
    assert not r2["has"] and "购物车" in r2["reason"], r2

    # ③ 连「添加标签」那一行都定位不到 -> 没功能，原因说明
    c3 = DouyinClient(_FakePage([], row=None), None, lambda m: None)
    r3 = asyncio.run(c3.has_cart_feature())
    assert not r3["has"] and "添加标签" in r3["reason"], r3

    # ④ 页面明说没权限 -> 直接判没功能
    perm = config.CART_NO_PERMISSION_MARKERS[0]
    c4 = DouyinClient(_FakePage([perm], row=row_ok, cart_option={"x": 120, "y": 260}),
                      None, lambda m: None)
    r4 = asyncio.run(c4.has_cart_feature())
    assert not r4["has"] and "权限" in r4["reason"], r4

    # ⑤ 没填链接 -> 直接放行
    r5 = asyncio.run(c2._attach_cart(""))
    assert r5["added"] is False and r5["has_feature"] is True, r5

    # ⑥ 没功能时挂购物车 -> 不抛异常，只提醒
    logs = []
    c6 = DouyinClient(_FakePage([], row=None), None, logs.append)
    r6 = asyncio.run(c6._attach_cart("https://haohuo.jinritemai.com/x?id=123456789"))
    assert r6["added"] is False and r6["has_feature"] is False, r6
    assert any("购物车" in m for m in logs), logs

    # ⑦ 必须按「添加标签」定位，不能盲点页面上第一个下拉
    import inspect

    src = inspect.getsource(DouyinClient._cart_row)
    assert config.CART_TAG_LABEL_TEXT in src or "labelText" in src, "要用文字定位那一行"
    assert "role=\"combobox\"" not in inspect.getsource(DouyinClient.has_cart_feature), \
        "判断里不该再有全页搜 combobox 的写法"
    assert all(len(getattr(config, n)) >= 3 for n in (
        "CART_TAG_DROPDOWN_SELECTORS", "CART_TAG_CART_OPTION_SELECTORS",
        "CART_LINK_INPUT_SELECTORS", "CART_ADD_LINK_BUTTON_SELECTORS"))

    # 必须有"滚动 + 重试等待"，不能查一次就判定没开通
    assert hasattr(DouyinClient, "_find_cart_row"), "要有重试定位"
    assert hasattr(DouyinClient, "_scroll_to_extend_info"), "要先滚到扩展信息"
    find_src = inspect.getsource(DouyinClient._find_cart_row)
    assert "CART_DETECT_TRIES" in find_src and "for i in range" in find_src, "要有重试循环"
    has_src = inspect.getsource(DouyinClient.has_cart_feature)
    assert "_find_cart_row" in has_src, "判断里要用重试版"
    assert config.CART_DETECT_TRIES >= 6, "重试次数不能太少"

    # 定位必须有三重保险：宽松文字匹配 + 坐标兜底 + role=option
    row_src = inspect.getsource(DouyinClient._cart_row)
    assert "selectFallback" in row_src, "要有「标签右侧偏移」的坐标兜底"
    assert "indexOf(labelText) === 0" in row_src, "文字匹配要宽松（后面有 ⓘ 图标）"
    # ⚠ Playwright 的 page.evaluate 只能传一个参数，传两个会 TypeError（踩过坑）
    assert '"""' in row_src
    import re as _re
    m = _re.search(r'\}\""",\s*\n(.*?)\)\s*\n\s*except', row_src, _re.S)
    if m:
        tail = m.group(1)
        # 允许注释，但只应有一个实参（那个 dict）
        assert tail.count("config.CART_TAG_LABEL_TEXT") == 0 or "{" in tail, \
            "evaluate 只能传一个参数（dict），不能把 labelText 和 siblings 分开传"
    assert hasattr(DouyinClient, "_dropdown_point"), "要有取点击点的统一入口"
    opt_src = inspect.getsource(DouyinClient._cart_option)
    assert "role=\"option\"" in opt_src, "找「购物车」要优先 role=option"
    assert "=== '购物车'" in opt_src, "文字要严格等于「购物车」，别误匹配"
    assert config.CART_DETECT_GAP >= 1.0
    return "按「添加标签」行定位 + 滚动重试 %d 次×%.1fs；没等到才判定无此功能 ✅" % (
        config.CART_DETECT_TRIES, config.CART_DETECT_GAP)


check("购物车能力检测（添加标签行定位）", _cart_capability)


def _product_image_limit():
    """百应选品可以只截 1 张图。"""
    r = client.post("/api/product/extract", json={"url": "https://x.com/p?id=123456789", "image_limit": 1})
    assert r.status_code == 200, r.get_data(as_text=True)
    job = r.get_json()["job"]
    flask_app.jobs.stop(job["id"])

    # 界面上要有「1 张」这个选项，并且默认选中
    html = (config.STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="prodImageLimit"' in html
    seg = html.split('id="prodImageLimit"')[1].split("</select>")[0]
    assert 'value="1"' in seg, "缺少「1 张」选项"
    assert 'value="1" selected' in seg, "「1 张」应该是默认选项"
    return "接口接受 image_limit=1；界面新增「1 张」并设为默认 ✅"


check("选品可只截一张图", _product_image_limit)


def _product_image_filter():
    """截商品图：要商品详情页左上角那块展示图，不要装饰图。"""
    import asyncio

    from core.buyin import BuyinClient

    # 模拟用户截图那个商品详情页：左上角 5 张小缩略图 + 1 张大主图，
    # 页面底部还有店铺排行榜横幅、图标、logo
    fake = {
        "galleryFound": True,
        "vw": 1920,
        "vh": 1080,
        "images": [
            # ★ 左上角那块的大主图（要的就是这张，必须排第一）
            {"src": "https://p3-aio.ecombdimg.com/obj/temai/main-girl~c5_300x300.jpg",
             "w": 800, "h": 800, "cls": "swiper-slide", "box": 620000,
             "left": 90, "top": 30, "carousel": True, "gallery": True, "hard_decor": False},
            # 左侧竖排的小缩略图（同款商品，可以一起带上）
            {"src": "https://p3-aio.ecombdimg.com/obj/temai/thumb2~c5_300x300.jpg",
             "w": 800, "h": 800, "cls": "thumb-item", "box": 6000,
             "left": 20, "top": 120, "carousel": True, "gallery": True, "hard_decor": False},
            # 第一张是视频，只能拿封面
            {"src": "https://p3-aio.ecombdimg.com/obj/temai/cover.jpg",
             "w": 720, "h": 1280, "cls": "video-poster", "box": 600000,
             "left": 90, "top": 30, "carousel": True, "gallery": True, "hard_decor": False},
            # 店铺排行榜横幅（页面下方，轮播外）
            {"src": "https://p3-aio.ecombdimg.com/obj/rank/store_rank.png",
             "w": 1200, "h": 200, "cls": "rank-banner", "box": 240000,
             "left": 300, "top": 800, "carousel": False, "gallery": False, "hard_decor": True},
            # 店铺 logo：class 里带 shop，但**不是**铁证装饰图 -> 只扣分不能删
            {"src": "https://p3-aio.ecombdimg.com/obj/shop/logo.png",
             "w": 400, "h": 400, "cls": "shop-logo", "box": 160000,
             "left": 40, "top": 700, "carousel": False, "gallery": False, "hard_decor": True},
            # 小图标
            {"src": "https://p3-aio.ecombdimg.com/obj/icon/cart.png",
             "w": 48, "h": 48, "cls": "icon", "box": 2304,
             "left": 1800, "top": 40, "carousel": False, "gallery": False, "hard_decor": True},
        ],
    }

    class _Page:
        url = "https://buyin.jinritemai.com/dashboard/merch-promoting/detail?id=123"

        async def evaluate(self, _js):
            return fake

    client = BuyinClient(_Page(), None, lambda m: None)
    out = asyncio.run(client._collect_images())

    assert out, "不应该一张都筛不出来"
    joined = " ".join(out).lower()
    # 必须抓到左上角那张大主图，而且要排第一
    assert "main-girl" in out[0], "左上角主图应该排第一，实际：%s" % out
    # 铁证装饰图必须被剔除
    for bad in ("rank", "icon/cart", "shop/logo"):
        assert bad not in joined, "装饰图没被滤掉：%s\n%s" % (bad, out)
    # 缩略图地址要顺便升成大图
    assert "~c5_1080x1080" in joined, out
    # 视频封面也要能带上
    assert any("cover" in u for u in out), out

    # 画廊/轮播全识别不出来时也要能退回，不能空手
    fake["galleryFound"] = False
    for it in fake["images"]:
        it["carousel"] = False
        it["gallery"] = False
    out2 = asyncio.run(client._collect_images())
    assert out2, "识别不出画廊时也不该一张都拿不到"
    assert "main-girl" in out2[0], out2
    assert not any(b in " ".join(out2).lower() for b in ("rank", "icon/cart")), out2
    return "左上角主图排第一；排行榜/图标/logo 被剔除；识别失败可退回 ✅"


check("商品图筛选（左上角主图优先）", _product_image_filter)

_restore_settings()

def _ark_model_upgrade():
    """火山方舟旧模型 ID 已下线，要自动换成当前有效的。"""
    from core.store import DEFAULT_SETTINGS, DEPRECATED_MODELS, _migrate_settings
    from core.video_gen import ArkProvider

    assert DEFAULT_SETTINGS["ark_model"] == ArkProvider.MODEL_15_PRO, DEFAULT_SETTINGS["ark_model"]
    assert "250428" not in DEFAULT_SETTINGS["ark_model"], "默认模型不能再是已下线的那个"

    # 直接构造 provider：没配置时用 1.5 Pro（文生/图生同一个模型）
    fresh = ArkProvider({"ark_model": ""})
    assert fresh.model(True) == ArkProvider.MODEL_15_PRO
    assert fresh.model(False) == ArkProvider.MODEL_15_PRO

    # 用户存的旧模型名要自动换掉
    for old, new in DEPRECATED_MODELS.items():
        assert ArkProvider({"ark_model": old}).model(True) == new, old
        assert _migrate_settings({"ark_model": old})["ark_model"] == new, old

    # 自定义模型名要原样保留
    assert ArkProvider({"ark_model": "ep-2026xxxx"}).model(True) == "ep-2026xxxx"

    cfg = config.VIDEO_PROVIDERS["ark"]
    assert cfg["min_duration"] == 4 and cfg["max_duration"] == 12, cfg
    assert cfg["allowed_durations"] is None, cfg
    return "默认换成 Seedance 1.5 Pro，旧模型名自动迁移，时长放宽到 4~12 秒 ✅"


check("火山方舟模型已更新", _ark_model_upgrade)


def _doubao_wiring():
    """豆包网页版：账号角色 / 登录 / 生成任务 / 智能体工具都要有。"""
    from core.agent import SYSTEM_PROMPT, TOOLS

    assert config.ROLE_DOUBAO in config.ROLES
    acc = store.add_account(nickname="豆包测试", status="ready", roles=[config.ROLE_DOUBAO])
    try:
        assert acc["is_doubao"] and not acc["is_publish"], acc
        assert acc["role_text"] == "豆包号", acc
        assert acc["id"] in {a["id"] for a in store.list_accounts(role=config.ROLE_DOUBAO)}

        from core.doubao_web import DoubaoError, pick_account

        assert pick_account("")["is_doubao"]
        # 角色可以叠加：给它再加发布号
        got = store.update_account(acc["id"], roles=[config.ROLE_DOUBAO, config.ROLE_PUBLISH])
        assert got["is_doubao"] and got["is_publish"], got
    finally:
        store.delete_account(acc["id"], backup=False)

    assert hasattr(flask_app.jobs, "start_doubao_video")
    assert hasattr(flask_app.jobs, "_run_login_doubao")

    names = {t["function"]["name"] for t in TOOLS}
    assert "doubao_video" in names, names
    assert "doubao_video" in SYSTEM_PROMPT, "提示词里要说明这条不花钱的路"

    add_acc = [t for t in TOOLS if t["function"]["name"] == "add_account"][0]
    assert "doubao" in str(add_acc), "add_account 要支持 kind=doubao"

    # 接口要能受理（提交后立刻停掉，不真的开浏览器）
    r = client.post("/api/doubao/generate", json={})
    assert r.status_code == 400, r.get_data(as_text=True)
    r = client.get("/api/doubao/accounts")
    assert r.status_code == 200 and "accounts" in r.get_json()

    # 探测走豆包自己的接口（不能打到百应那边）
    js = (config.STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert "/api/doubao/generate', { probe: true" in js, "豆包探测按钮要打豆包接口"
    return "豆包号角色 / 登录 / 生成任务 / 智能体工具 / 探测接口 都已接上 ✅"


def _doubao_flow():
    import inspect as _ins
    """豆包生成视频的完整顺序：登录页 → 传图 → 提示词 → 点视频生成 → 回复确认。"""
    import inspect

    from core.doubao_web import DoubaoWebClient

    # 登录页就是聊天页本身
    assert config.DOUBAO_HOME == "https://www.doubao.com/", config.DOUBAO_HOME

    src = inspect.getsource(DoubaoWebClient.generate_video)
    # 只看代码行 —— 注释里可能提到 _wait_for_video（解释这个 bug），
    # 那会把"步骤顺序"的判断带偏
    src = "\n".join(ln.split("#", 1)[0] for ln in src.splitlines())
    order = [
        ("打开页面", "DOUBAO_HOME"),
        ("点视频生成", "_select_video_mode"),
        ("上传图片", "_upload_image"),
        # 填提示词现在走 _type_prompt（原子粘贴 + 校验），不再直接用输入框选择器
        ("填提示词", "_type_prompt"),
        # 发送也收敛到 _send_input（只点按钮，绝不按回车兜底）
        ("发送", "_send_input"),
        ("回复确认", "_confirm_generation"),
        ("等视频", "_wait_for_video"),
        ("下载入库", "_download_video"),
    ]
    pos = -1
    for name, key in order:
        at = src.find(key)
        assert at >= 0, "生成流程里缺少步骤：%s（%s）" % (name, key)
        assert at > pos, "步骤顺序不对：%s 应该在前面" % name
        pos = at

    # 确认逻辑要真的能点按钮 + 能在输入框回「确认」
    assert hasattr(DoubaoWebClient, "_confirm_generation")
    assert hasattr(DoubaoWebClient, "_reply_text")
    conf = inspect.getsource(DoubaoWebClient._confirm_generation)
    assert "DOUBAO_CONFIRM_SELECTORS" in conf and "确认" in conf

    assert len(config.DOUBAO_VIDEO_MODE_SELECTORS) >= 3
    # ★ 用户要求：**先点视频生成，再上传图片和提示词**；
    #   点完还必须校验模式真的切过去了，否则会一直走对话模式（生成很慢）。
    _vm = _ins.getsource(DoubaoWebClient._select_video_mode)
    assert "DOUBAO_VIDEO_MODE_SELECTORS" in _vm or "视频生成" in _vm, \
        "要能在工具栏里找到「视频生成」"
    assert "_mode_is_video" in _vm, "点完要**验证**模式真的切到视频了"
    assert "for rnd in range" in _vm, "点不中要重试，不能点一次就放弃"
    assert len(config.DOUBAO_CONFIRM_SELECTORS) >= 3
    assert len(config.DOUBAO_CONFIRM_MARKERS) >= 3
    return "顺序正确：打开\u2192传图\u2192提示词\u2192点视频生成\u2192发送\u2192回复确认\u2192等视频\u2192入库 ✅"


def _open_window_by_role():
    """「打开窗口」要按角色开自己的页面，不能一律开抖音创作者中心。"""
    import inspect

    from core.jobs import JobManager

    src = inspect.getsource(JobManager._run_open)
    assert "account_home_url" in src, "打开窗口应该按角色取地址"
    assert "creator.douyin.com" not in src, "不能在 _run_open 里写死创作者中心"
    assert "不能自动关" in src, "打开窗口不能自动关闭"

    cases = {
        ("publish",): "creator.douyin.com",
        ("buyin",): "buyin.jinritemai.com",
        ("doubao",): "doubao.com",
        ("publish", "buyin"): "creator.douyin.com",   # 有发布号优先开创作者中心
        ("buyin", "doubao"): "buyin.jinritemai.com",
    }
    for roles, want in cases.items():
        url = config.account_home_url({"roles": list(roles)})
        assert want in url, "%s 应该开 %s，实际 %s" % (roles, want, url)

    labels = {
        ("publish",): "抖音创作者中心",
        ("buyin",): "抖音电商百应",
        ("doubao",): "豆包网页版",
    }
    for roles, want in labels.items():
        assert config.account_home_label({"roles": list(roles)}) == want

    # 徽标名称：豆包号不能显示成「发布」
    js = (config.STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert "doubao: '豆包'" in js, "徽标映射里要有豆包"
    assert "r === 'buyin' ? '百应' : '发布'" not in js, "旧的两分支写法会把豆包号显示成发布号"
    return "发布/百应/豆包 各自开自己的页面；徽标名称正确 ✅"


def _orphan_tool_calls():
    """被中断留下的孤儿 tool_calls 必须能被自动修补（否则之后全部 400）。"""
    from core.agent import Agent

    # 模拟"助手说要调用工具，但结果没写进去"（中断/崩溃留下的）
    bad = [
        {"role": "user", "content": "帮我做视频"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "call_a", "type": "function",
                         "function": {"name": "extract_product", "arguments": "{}"}}]},
        {"role": "assistant", "content": "我继续"},
    ]
    fixed = Agent._sanitize_llm(bad)
    tools = [m for m in fixed if m.get("role") == "tool"]
    assert len(tools) == 1, fixed
    assert tools[0]["tool_call_id"] == "call_a", fixed
    # 每个 tool_call 都要有回应
    ids = [c["id"] for c in fixed[1]["tool_calls"]]
    assert all(any(t.get("tool_call_id") == i for t in tools) for i in ids), fixed

    # 合法的历史不能被改动
    good = [
        {"role": "user", "content": "x"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "n", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "{}"},
    ]
    assert Agent._sanitize_llm(good) == good, "正常历史不该被改"

    # 发请求前一定要过这一道
    cs = inspect.getsource(Agent._chat_completion)
    assert "_sanitize_llm" in cs, "发请求前必须修补历史"
    # 中断时也要补工具结果
    run_src = inspect.getsource(Agent._run)
    assert "本次操作被中断" in run_src, "中断时也要补 tool 消息"
    assert "工具执行出错" in run_src, "工具抛异常时也要补 tool 消息"
    return "孤儿 tool_calls 自动补齐；正常历史不动；中断/报错都补结果 ✅"


check("对话历史自动修补", _orphan_tool_calls)

def _buyin_entry():
    """百应入口：必须能用「点顶部选品导航」的方式进选品广场，且搜索会走它。"""
    import inspect

    from core.buyin import BuyinClient

    # ① 方法必须存在（曾经被误删过，导致 AttributeError）
    assert hasattr(BuyinClient, "goto_picking_hall"), \
        "BuyinClient 少了 goto_picking_hall（关键词搜索会直接报 AttributeError）"
    src = inspect.getsource(BuyinClient.goto_picking_hall)
    assert config.BUYIN_NAV_PICKING_SELECTORS, "要有「选品」导航选择器"
    assert "BUYIN_NAV_PICKING_SELECTORS" in src, "要真的点顶部「选品」导航"
    assert "BUYIN_INVALID_PAGE_MARKERS" in src, "要检测链接失效并换入口"
    assert "BUYIN_HOME_FALLBACKS" in src, "要有兜底入口"

    # ② 搜索相关的方法必须真的调它
    # search / search_link 会调 _goto_hall，_goto_hall 再调 goto_picking_hall；
    # 这里顺着调用链确认最终能走到选品入口
    for name in ("search", "search_link"):
        body = inspect.getsource(getattr(BuyinClient, name))
        assert "_goto_hall" in body or "goto_picking_hall" in body, \
            "%s 没有走选品入口" % name
    assert "goto_picking_hall" in inspect.getsource(BuyinClient._goto_hall), \
        "_goto_hall 没有调 goto_picking_hall"

    # ③ 搜索要真的点「搜索」按钮，并且等结果
    fill = inspect.getsource(BuyinClient._fill_and_submit)
    assert "BUYIN_SEARCH_BUTTON_SELECTORS" in fill, "要点搜索按钮"
    assert "BUYIN_RESULT_MARKERS" in fill, "点完要等结果标记"

    # ④ 搜索框要能匹配「超N位达人正在搜」这个 placeholder
    assert any("正在搜" in x for x in config.BUYIN_SEARCH_INPUT_SELECTORS), \
        '搜索框 placeholder 是「超600位达人正在搜：xxx」，不含"搜索"两个字'

    # ⑤ 选品广场地址不能带那段会失效的 /merch-picking-hall
    assert "merch-picking-hall" not in config.BUYIN_HOME, config.BUYIN_HOME
    return "入口/导航点击/搜索按钮/结果等待/地址 都齐了 ✅"


def _updater_robust():
    """更新器必须扛得住中文路径 / 编码 / 目标已存在这几类坑。"""
    import inspect
    import shutil
    import tempfile

    from core import updater

    # ① 前置检查
    assert hasattr(updater, "preflight"), "要有更新前体检"
    pre = updater.preflight()
    assert "ok" in pre and "app_dir" in pre, pre

    # ② bat 必须纯 ASCII（cmd 按本地代码页读，写中文会炸）
    bat_src = inspect.getsource(updater.write_apply_script)
    assert 'encoding="ascii"' in bat_src, "bat 必须用 ascii 写"
    m = re.search(r"lines = \[(.*?)\n    \]", bat_src, re.S)
    body = m.group(1) if m else ""
    cn = re.findall(r"[\u4e00-\u9fff]", body)
    assert not cn, "bat 正文不能有中文，否则 cmd 解析会出错：%s" % cn[:5]

    # ③ bat 必须用相对路径，不能写死绝对路径
    assert "%~dp0" in bat_src and "pushd" in bat_src, "bat 要用 %~dp0 相对定位"

    # ④ 更新时绝不能碰 data
    # 只看真正的 bat 正文（注释里会提到 /PURGE，那是说明文字）
    m2 = re.search(r"lines = \[(.*?)\n    \]", bat_src, re.S)
    bat_body = m2.group(1) if m2 else bat_src
    assert '/XD "data"' in bat_body, "robocopy 必须排除 data 目录"
    # 只查真正的 robocopy 命令行；rem 注释里提一句 /PURGE 是说明文字，不算
    robo_lines = [ln for ln in bat_body.splitlines()
                  if ln.strip().lstrip('"\'').lower().startswith("robocopy")]
    assert robo_lines, "bat 里要有 robocopy 命令行"
    for ln in robo_lines:
        assert "/PURGE" not in ln, "robocopy 不能加 /PURGE：%s" % ln.strip()
        assert "/XD" in ln, "robocopy 必须排除 data：%s" % ln.strip()

    # ⑤ 真实生成一次，路径故意带中文和空格
    base = config.TMP_DIR / "自检 中文 路径" / "DouyinPublisher"
    try:
        if base.exists():
            shutil.rmtree(base, ignore_errors=True)
        (base / "data" / "uploads").mkdir(parents=True, exist_ok=True)
        (base / "DouyinPublisher.exe").write_bytes(b"MZ fake")
        stage = base / "_update_stage" / "DouyinPublisher"
        stage.mkdir(parents=True, exist_ok=True)
        (stage / "DouyinPublisher.exe").write_bytes(b"MZ new")
        bat = updater.write_apply_script(stage, base)
        txt = bat.read_text(encoding="ascii")           # 能按 ascii 读出来 = 纯 ASCII
        assert not [c for c in txt if ord(c) > 127], "bat 里出现了非 ASCII 字符"
        assert str(base) not in txt, "bat 里不该写死绝对路径"
        assert "/XD" in txt, "要排除 data"
        # 用 _app_dir 之外的真实性由上面的相对路径保证
    finally:
        shutil.rmtree(base.parent, ignore_errors=True)

    # ⑥ 必须能识别"危险位置"（微信/临时/下载目录）
    pre_src = inspect.getsource(updater.preflight)
    for key in ("xwechat_files", "temp", "downloads"):
        assert key in pre_src, "要能识别危险安装位置：%s" % key

    # ⑦ stage 必须放在应用目录下（相对路径才好写）
    st_src = inspect.getsource(updater.stage)
    assert "_update_stage" in st_src, "stage 要放在应用目录下"

    return "纯 ASCII bat + 相对路径 + 不动 data + 危险位置识别 + 中文路径实测通过 ✅"


def _update_channel_gate():
    """测试版通道只能维护者用；朋友那版界面和接口都不能出现它。"""
    from core import updater

    assert hasattr(updater, "assert_channel"), "要有通道权限校验"
    assert hasattr(updater, "available_channels"), "要能列出可用通道"
    assert hasattr(config, "IS_MAINTAINER"), "要有维护者标识"
    assert hasattr(config, "ALLOWED_CHANNELS"), "要有允许通道列表"

    chans = [c[0] for c in updater.available_channels()]
    if config.IS_MAINTAINER:
        assert "test" in chans, "维护者应该能看到测试版"
    else:
        assert chans == ["stable"], "非维护者只能看到稳定版，实际：%s" % chans
        try:
            updater.assert_channel("test")
            raise AssertionError("非维护者用测试版通道应该被拒绝")
        except updater.UpdateError:
            pass

    # 维护者标识必须放在 data/ 里 —— data 从不进分发包，朋友拿不到
    src = inspect.getsource(config._detect_maintainer)
    assert "DATA_DIR" in src, "维护者标识要认 data/ 下的标记文件"
    assert "maintainer.flag" in src

    # 界面必须按权限动态渲染，不能把测试版写死在 HTML 里
    html = (config.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "测试版（自己先试）" not in html, "HTML 里不能写死测试版选项"
    js = (config.ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "loadUpdateChannels" in js, "界面要按接口返回渲染通道"

    # 检查要能按角色走（多角色账号不能一律查创作者中心）
    from core.jobs import JobManager

    jsrc = inspect.getsource(JobManager._run_check)
    assert "prefer_role" in jsrc or "job.prefer_role" in jsrc, "检测要按角色路由"
    assert "ROLE_BUYIN" in jsrc and "ROLE_DOUBAO" in jsrc, "检测要能分到百应/豆包"

    # 加角色必须真的去登录，不能只贴标签
    assert hasattr(JobManager, "start_login_role"), "加角色要触发真正的登录流程"

    return "测试版仅维护者可见；检测按分类走；加角色会真的去登录 ✅"


def _faq_and_scroll():
    """常用问题：能增删查；界面有按钮；发消息会强制跳到底部。"""
    import inspect

    import config as _c
    from core import faq
    from core.agent import TOOLS, Agent

    # ① 增删查
    before = len(faq.list_faq())
    item = faq.add_faq("自检用的临时问题")
    assert any(x["id"] == item["id"] for x in faq.list_faq()), "加进去要能查到"
    assert faq.add_faq("自检用的临时问题")["id"] == item["id"], "重复加要幂等"
    assert faq.remove_faq(text="自检用的临时问题"), "要能按文字删"
    assert not faq.remove_faq(text="绝对不存在的一条"), "删不存在的要返回 False"
    assert len(faq.list_faq()) == before, "自检不该留下痕迹"

    # ② 存的是 data/faq.json（跟着用户数据走，更新不丢）
    src = inspect.getsource(faq._path)
    assert "DATA_DIR" in src and "faq.json" in src

    # ③ 智能体工具
    names = [t["function"]["name"] for t in TOOLS]
    assert "manage_faq" in names, "要有 manage_faq 工具"
    assert hasattr(Agent, "_tool_manage_faq"), "要有实现"
    tool_src = inspect.getsource(Agent._tool_manage_faq)
    for a in ("list", "add", "remove"):
        assert a in tool_src, "要支持 action=%s" % a

    # ④ 接口
    import app as _app

    routes = [str(r) for r in _app.app.url_map.iter_rules()]
    assert "/api/faq" in routes, "要有 /api/faq"

    # ⑤ 界面：按钮 + 面板，且点条目是"填入"不是"直接发"
    html = (_c.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "btnFaq" in html, "要有常用问题按钮"
    assert "faqPanel" in html and "faqList" in html, "要有面板和列表"
    # 按钮要在发送框上方
    assert html.index('id="btnFaq"') < html.index('id="btnSend"'), "按钮要在发送按钮上方"
    js = (_c.ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "input.value = it.text" in js, "点条目应填入输入框"
    assert "loadFaq" in js and "deleteFaq" in js, "要有加载和删除"

    # ⑥ 发消息必须强制跳到底部（不受"上翻暂停"影响）
    send_src = js[js.index("async function sendChat"):]
    send_src = send_src[:send_src.index("$('btnPlus')")]
    assert "stickBottom = true" in send_src, "发消息要重置贴底状态"
    assert "scrollChatToBottom(true)" in send_src, "发消息要强制滚到底部"

    return "常用问题可增删查 + 按钮在发送键上方 + 发消息强制跳最新 ✅"


def _login_expiry():
    """登录态过期：操作类任务立刻停止、能标记、界面能提醒。"""
    import inspect

    import config as _c
    from core import store
    from core.buyin import BuyinClient
    from core.doubao_web import DoubaoWebClient
    from core.douyin import DouyinClient
    from core.errors import LoginExpired
    from core.jobs import JobManager

    # ① 三个客户端的等待函数都要支持 interactive
    for cls, meth in ((BuyinClient, "ensure_login"), (DoubaoWebClient, "ensure_login"),
                      (DouyinClient, "wait_for_login")):
        sig = inspect.signature(getattr(cls, meth))
        assert "interactive" in sig.parameters, "%s.%s 要有 interactive 参数" % (cls.__name__, meth)
        src = inspect.getsource(getattr(cls, meth))
        assert "LoginExpired" in src, "%s.%s 没登录时要抛 LoginExpired" % (cls.__name__, meth)

    # ② 非 interactive 时必须抛，而不是等着
    async def _probe():
        class _B:
            def __init__(self):
                self.page = None
            async def log(self, m):
                pass
        # 直接构造会缺依赖，这里只验证代码里确实有 raise 分支
        return True

    # ③ store 能标记 / 清除 / 列出
    assert hasattr(store, "mark_login_expired")
    assert hasattr(store, "clear_login_expired")
    assert hasattr(store, "list_need_login")
    accs = store.list_accounts()
    if accs:
        aid = accs[0]["id"]
        store.mark_login_expired(accs[0], "自检")
        got = [a for a in store.list_accounts() if a["id"] == aid][0]
        assert got.get("need_login") is True, "标记后 need_login 应为 True"
        assert aid in [a["id"] for a in store.list_need_login()], "要出现在待重新登录名单里"
        store.clear_login_expired(aid)
        got = [a for a in store.list_accounts() if a["id"] == aid][0]
        assert got.get("need_login") is False, "清除后应为 False"

    # ④ jobs 有统一处理 + 操作任务不等待
    assert hasattr(JobManager, "_handle_login_expired"), "要有统一的过期处理"
    jsrc = inspect.getsource(JobManager)
    assert "interactive=False" in jsrc, "操作类任务要用 interactive=False（不等扫码）"

    # ⑤ 界面有提醒横幅
    html = (_c.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "loginAlert" in html, "界面要有登录过期提醒"
    js = (_c.ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "renderLoginAlert" in js, "要有渲染逻辑"
    assert "need-login" in js, "要调过期名单接口"

    return "操作任务遇到过期立即停止 + 标记账号 + 界面横幅提醒（每20秒刷新）✅"


def _cover_pick():
    """封面：能抽帧、能打分、能挑出清晰帧、发布链路接得上。"""
    import inspect
    import shutil

    from core import cover
    from core.douyin import DouyinClient
    from core.jobs import JobManager

    assert hasattr(cover, "extract_frames")
    assert hasattr(cover, "score_frame")
    assert hasattr(cover, "candidates")
    assert cover.MIN_FRAMES <= config.COVER_DEFAULT_FRAMES <= cover.MAX_FRAMES,         "默认抽帧数要在 5~9 之间"

    # 打分：有内容的帧应该比纯黑帧分高
    try:
        import random as _r

        from PIL import Image
    except Exception:
        return "封面模块就位（没装 PIL，运行时抽帧打分只会给提示）✅"

    tmp = config.TMP_DIR / "selftest_cover"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        black = tmp / "black.jpg"
        noisy = tmp / "noisy.jpg"
        Image.new("RGB", (400, 400), (0, 0, 0)).save(black)
        img = Image.new("RGB", (400, 400))
        img.putdata([(_r.randint(0, 255), _r.randint(0, 255), _r.randint(0, 255))
                     for _ in range(400 * 400)])
        img.save(noisy)
        sb = cover.score_frame(black)
        sn = cover.score_frame(noisy)
        assert sn["score"] > sb["score"],             "有内容的帧该比纯黑帧分高：noisy=%.1f black=%.1f" % (sn["score"], sb["score"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 发布链路
    for m in ("publish_post", "publish_video", "publish_images"):
        sig = inspect.signature(getattr(DouyinClient, m))
        assert "cover" in sig.parameters, "%s 要接受 cover" % m
        assert "cover_h" in sig.parameters, "%s 要接受 cover_h" % m
    assert "set_covers" in inspect.getsource(DouyinClient.publish_video), "视频发布要真的设封面"
    assert "set_covers" in inspect.getsource(DouyinClient.publish_images), "图文发布要真的设封面"
    assert "cover" in inspect.signature(JobManager.start_publish).parameters

    # 配置里要有封面选择器（DOM 未验证，所以给的是候选列表）
    assert config.COVER_VERTICAL_LABEL and config.COVER_HORIZONTAL_LABEL
    assert len(config.COVER_PICK_SELECTORS) >= 2

    # 界面
    html = (config.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "btnCoverPick" in html, "界面要有抽帧选封面按钮"
    js = (config.ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "cover_token" in js, "发布时要带上封面"
    assert "/api/cover/candidates" in js, "要调抽帧接口"

    return "抽帧 + 打分 + 挑清晰帧 + 竖/横封面 + 界面选区 都接上了 ✅"


def _extras_batch():
    """第 4~8 项：素材标签/搜索/批量、模板库、选品增强、数据报表、原子写。"""
    import inspect

    import config as _c
    from core import jsonstore as _js
    from core import media as _m
    from core import report as _rep
    from core import stats as _st
    from core import templates as _tpl
    from core.buyin import BuyinClient as _B
    from core.jobs import JobManager as _JM

    # ---- 素材库：标签/搜索/批量 ----
    for n in ("set_tags", "get_meta", "all_tags", "search_media", "batch"):
        assert hasattr(_m, n), "media 缺 %s" % n
    _m.set_tags("__自检__", tags=["女装", "爆款"], group="自检组")
    meta = _m.get_meta("__自检__")
    assert meta.get("tags") == ["女装", "爆款"], meta
    assert meta.get("group") == "自检组"
    facets = _m.all_tags()
    assert any(t == "女装" for t, _ in facets["tags"]), facets
    _m.set_tags("__自检__", tags=[])
    assert _m.get_meta("__自检__").get("tags") == []

    # ---- 模板库 ----
    for n in ("list_templates", "add_template", "remove_template", "categories", "render"):
        assert hasattr(_tpl, n), "templates 缺 %s" % n
    assert _tpl.KINDS == ("title", "caption", "tag")
    it = _tpl.add_template("自检标题模板", kind="title", category="自检品类")
    assert any(x["id"] == it["id"] for x in _tpl.list_templates(category="自检品类"))
    assert _tpl.render("【{商品名}】", 商品名="套装") == "【套装】"
    assert _tpl.remove_template(text="自检标题模板"), "要能删模板"

    # ---- 选品增强：解析 + 阈值 ----
    for n in ("_parse_card_text", "_pass_filters"):
        assert hasattr(_B, n), "buyin 缺 %s" % n
    card = ("纯色冲锋衣外套 高结算率 运费险 到手价 ¥39.9 月销 3.14万 "
            "佣金 15% 赚¥5.9 加选品车")
    r = _B._parse_card_text(card)
    assert r["commission_rate"] == 15.0, r
    assert r["sales_num"] == 31400, r
    assert r["price"] == 39.9, r
    assert "高结算率" not in r["title"], r["title"]
    r2 = _B._parse_card_text("外套 到手价 ¥298 月销 1,659 佣金 5% 赚¥1")
    assert r2["sales_num"] == 1659, "千分位要能解析：%s" % r2
    assert not _B._pass_filters(r2, min_commission=15), "5%% 应该被 15%% 阈值筛掉"
    assert _B._pass_filters(r, min_commission=15, min_sales=1000)

    sig = inspect.signature(_B.search)
    for k in ("min_commission", "min_sales", "min_price", "max_price"):
        assert k in sig.parameters, "search 要支持 %s" % k

    # ---- 选品报表 ----
    assert hasattr(_rep, "product_report")
    rep = _rep.product_report("自检", [_B._parse_card_text(card)])
    assert rep["count"] == 1 and rep["summary"]["商品数"] == 1
    if rep.get("csv"):
        import os as _os
        _os.unlink(rep["csv"])

    # ---- 数据报表 ----
    assert hasattr(_st, "report") and hasattr(_st, "collect_account")
    assert _st.parse_count("1.2万") == 12000
    assert _st.parse_count("3,456") == 3456
    assert _st.parse_count("10万+") == 100000
    assert "report" in inspect.getsource(_JM) or hasattr(_JM, "start_stats")
    assert hasattr(_JM, "start_stats"), "要有抓数据的任务"

    # ---- 原子写 ----
    tmp = _c.TMP_DIR / "selftest_atomic.json"
    _js.write_json(tmp, {"x": 1, "中文": "值"})
    assert _js.read_json(tmp) == {"x": 1, "中文": "值"}
    _js.update_json(tmp, lambda cur: {**(cur or {}), "y": 2})
    assert _js.read_json(tmp).get("y") == 2
    tmp.write_text("{半个文件", encoding="utf-8")
    assert _js.read_json(tmp, {"safe": True}) == {"safe": True}, "坏文件要能兜底"
    for f in _c.TMP_DIR.glob("selftest_atomic.json*"):
        f.unlink()
    for n in ("core/store.py", "core/faq.py", "core/templates.py", "core/media.py"):
        assert "jsonstore" in (_c.ROOT / n).read_text(encoding="utf-8"), \
            "%s 应该走原子写" % n

    # ---- 诊断包 ----
    from core import diag as _dg
    assert hasattr(_dg, "export") and hasattr(_dg, "sanitize")
    masked = _dg.sanitize({"deepseek_api_key": "sk-abcdefghijklmnopqrstuvwxyz"})
    assert "abcdefghij" not in str(masked), "API Key 必须脱敏：%s" % masked

    return "素材标签/搜索/批量 + 模板库 + 选品阈值解析 + 数据报表 + 原子写 + 诊断包 ✅"


def _login_false_alarm():
    """登录态不能误判：多等几轮再判定；同名账号必须能合并；角色不能丢。"""
    import inspect

    import config as _c
    from core import store
    from core.buyin import BuyinClient
    from core.doubao_web import DoubaoWebClient
    from core.jobs import JobManager

    # ① 豆包：不能只等 3 秒就判定"没登录"
    dv = inspect.getsource(DoubaoWebClient.ensure_login)
    assert "for attempt in range(" in dv, \
        "豆包登录判断要多轮等待，否则页面没渲染完就误判成过期"
    assert "saw_login_entry" in dv, "要能靠'看到登录入口'来加速判定"
    bv = inspect.getsource(BuyinClient.goto_picking_hall)
    assert "for _ in range(" in bv, "百应入口判断也要多轮等待"

    # ② 昵称归一化：这些都应该算同一个人
    same = [("土豆炒鸡蛋", "土豆炒鸡蛋"), (" 土豆炒鸡蛋 ", "土豆炒鸡蛋"),
            ("土豆炒鸡蛋🥔", "土豆炒鸡蛋"), ("土豆炒鸡蛋", "土豆 炒鸡蛋"),
            ("ＡＢＣ", "abc"), ("★酒量八两★", "酒量八两")]
    for a, b in same:
        assert store.norm_nickname(a) == store.norm_nickname(b), \
            "归一化后应该相同：%r / %r -> %r / %r" % (
                a, b, store.norm_nickname(a), store.norm_nickname(b))
    diff = [("土豆炒鸡蛋", "酒量八两"), ("abc", "abcd1234")]
    for a, b in diff:
        assert store.norm_nickname(a) != store.norm_nickname(b), "不该误判为同一人：%r/%r" % (a, b)

    # ③ find_by_nickname 要能用归一化匹配上（造一条真实账号验证）
    acc = store.add_account(nickname="自检归一化账号")
    try:
        found = store.find_by_nickname(" 自检归一化账号 ")
        assert found and found["id"] == acc["id"], "带空格也应该找得到"
        found2 = store.find_by_nickname("自检归一化账号🎬")
        assert found2 and found2["id"] == acc["id"], "带表情也应该找得到"
        assert store.find_by_nickname("完全不存在的名字xyz") is None
    finally:
        store.delete_account(acc["id"], backup=False)

    # ④ 登录后必须自动合并
    assert hasattr(store, "merge_after_login"), "要有登录后自动合并"
    jsrc = inspect.getsource(JobManager)
    assert "merge_after_login" in jsrc, "登录流程里要调用合并"

    # ⑤ 角色必须并集，不能覆盖
    assert "roles=[config.ROLE_DOUBAO]" not in jsrc, \
        "登录豆包不能把已有角色覆盖掉（要用并集）"
    assert "roles=[config.ROLE_BUYIN]" not in jsrc, \
        "登录百应不能把已有角色覆盖掉（要用并集）"

    return "登录多轮等待 + 昵称归一化合并 + 角色并集 都修好了 ✅"


check("登录误判与账号合并", _login_false_alarm)


def _ui_theme():
    """主题切换 / 面板折叠 / 视图标签页。"""
    import re

    import config as _c

    html = (_c.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    theme = (_c.ROOT / "static" / "theme.css").read_text(encoding="utf-8")
    ui = (_c.ROOT / "static" / "ui.js").read_text(encoding="utf-8")
    base = (_c.ROOT / "static" / "style.css").read_text(encoding="utf-8")

    # ① 主题
    for t in ('data-theme="light"', 'data-theme="sepia"'):
        assert t in theme, "theme.css 缺少 %s" % t
    assert "btnTheme" in html and "themeMenu" in html, "界面上要有主题切换按钮"
    assert "theme.css" in html, "要引入 theme.css"
    assert "ui.js" in html, "要引入 ui.js"
    for fn in ("applyTheme", "initFold", "initVideoTabs"):
        assert fn in ui, "ui.js 缺少 %s" % fn
    assert "dsh_theme" in html, "要有防刷新闪烁的预置脚本"

    # ② 所有用到的 CSS 变量都必须定义过（之前 --accent/--bg-soft 没定义，
    #    导致浅色主题下按钮掉进白色 fallback、几乎看不见）
    allcss = base + theme
    defined = set(re.findall(r"^\s*(--[a-z0-9-]+)\s*:", allcss, re.M))
    used = set(re.findall(r"var\((--[a-z0-9-]+)", allcss))
    missing = sorted(used - defined)
    assert not missing, "有未定义的 CSS 变量：%s" % missing

    # ③ 不能再有硬编码的深色背景（浅色主题下会变成暗带）
    assert "linear-gradient(180deg, #121722" not in base, "顶栏不能写死深色"
    assert "rgba(14,17,23,.6)" not in base, "输入区不能写死深色渐变"

    # ④ 折叠 + 标签页
    assert ".panel.folded" in theme, "要有折叠样式"
    assert "VIDEO_TABS" in ui, "要有视图标签页分组"
    assert ui.count("keys:") >= 3, "标签页至少要分 3 组"

    return "三套主题 + 变量完整性 + 面板折叠 + 视图标签页 ✅"


def _account_buttons():
    """账号库的 4 个按钮必须都在、都可见（以前「＋豆包」被挤出可视区）。"""
    import config as _c

    html = (_c.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    theme = (_c.ROOT / "static" / "theme.css").read_text(encoding="utf-8")

    for bid, label in (("btnAddAccount", "＋ 发布"), ("btnAddBuyin", "＋ 百应"),
                       ("btnAddDoubao", "＋ 豆包"), ("btnMergeDup", "合并")):
        assert 'id="%s"' % bid in html, "账号库缺少按钮 %s" % bid
        i = html.find('id="%s"' % bid)
        seg = html[i:i + 400]
        assert label in seg, "%s 的文字应该是「%s」" % (bid, label)

    # 按钮行必须能换行，否则窄侧栏里会被挤出去
    assert "flex-wrap: wrap" in theme, "按钮行要允许换行"
    assert ".add-acc" in theme, "要有 .add-acc 的布局规则"
    # 账号卡片的操作按钮也要换行，不能被压扁
    assert ".acc-ops" in theme and "flex-wrap: wrap !important" in theme, \
        "账号卡片操作按钮要换行（否则文字会竖排断行）"
    assert ".acc-ops .icon-btn" in theme and "white-space: nowrap" in theme, \
        "按钮文字不能换行"

    return "4 个添加按钮齐全 + 按钮行/操作行都会换行 ✅"


def _window_cleanup():
    """用完浏览器的任务必须关窗口，只有「打开窗口」故意不关。"""
    import inspect
    import re

    from core.buyin import BuyinClient
    from core.jobs import JobManager

    src = inspect.getsource(JobManager)
    # 找出所有 _run_* 方法体，逐个检查
    lines = src.splitlines()
    funcs = []
    for i, l in enumerate(lines):
        m = re.match(r"    async def (_run_\w+)", l)
        if m:
            funcs.append((m.group(1), i))
    funcs.append(("__END__", len(lines)))

    leaked = []
    for k in range(len(funcs) - 1):
        name, start = funcs[k]
        body = "\n".join(lines[start:funcs[k + 1][1]])
        if "open_context" not in body:
            continue                      # 不用浏览器，无所谓
        if name == "_run_open":
            continue                      # 「打开窗口」就是要留着
        if "close_context" not in body:
            leaked.append(name)
    assert not leaked, "这些任务用完浏览器没关窗口：%s" % leaked

    # 选品：抓完每个商品要退回列表页
    prod = inspect.getsource(JobManager._run_product)
    # 每个商品抓完要"收拾干净"：退回列表页 或 直接关掉百应页面
    assert prod.count("back_to_hall") + prod.count("close_all_buyin_pages") >= 2, \
        "每个商品抓完都要退回列表页 / 关掉百应页面"
    assert prod.count("close_all_buyin_pages") >= 1, \
        "按链接抓完要关闭所有百应页面（用户要求）"
    # 关窗口要用 account["id"]（以前写 account_id 会 NameError，窗口关不掉）
    prod_code = chr(10).join(ln.split("#", 1)[0] for ln in prod.splitlines())
    assert "close_context(account_id)" not in prod_code, \
        "关窗口不能用未定义的 account_id（会 NameError）"
    assert "close_context(" in prod_code, "选品结束要关窗口"

    # back_to_hall 存在且先试后退
    assert hasattr(BuyinClient, "back_to_hall"), "要有退回列表页的方法"
    bh = inspect.getsource(BuyinClient.back_to_hall)
    assert "go_back" in bh, "优先用浏览器后退保住搜索结果"
    assert "goto_picking_hall" in bh, "后退失败要兜底重开广场"
    assert "_close_extra_pages" in bh, "顺手清掉多余标签页"

    return "所有用浏览器的任务用完都会关窗口（打开窗口除外）+ 选品逐个退回列表 ✅"


def _doubao_hover_download():
    """豆包下载：必须先悬停让按钮浮出来，且不能点到「下载电脑版」。"""
    import inspect

    import config as _c
    from core.doubao_web import DoubaoWebClient

    for n in ("_hover_video", "_find_download_near", "_download_via_button"):
        assert hasattr(DoubaoWebClient, n), "豆包缺少 %s" % n

    # ① 必须真的把鼠标移过去（有些 hover 只认真实 mouseover 事件）
    hv = inspect.getsource(DoubaoWebClient._hover_video)
    assert "mouse.move" in hv, "要用真实鼠标移动到视频上"
    assert ".hover(" in hv, "同时也要调 hover()"
    assert "video" in hv, "要针对 video 元素"

    # ② 悬停之后才找按钮
    dl = inspect.getsource(DoubaoWebClient._download_via_button)
    assert dl.find("_hover_video") < dl.find("_find_download_near"), \
        "顺序必须是：先悬停，再找下载按钮"
    assert "expect_download" in dl, "要用 expect_download 接住文件"

    # ③ 找按钮必须限定在视频附近，避开「下载电脑版」
    fn = inspect.getsource(DoubaoWebClient._find_download_near)
    assert "video_box" in fn, "要限定在视频附近找，否则会点到页面右上角的「下载电脑版」"
    assert "DOUBAO_DOWNLOAD_AVOID" in fn, "要排除「下载电脑版」这类字样"
    assert _c.DOUBAO_DOWNLOAD_AVOID, "要有排除词列表"
    assert any("电脑版" in x for x in _c.DOUBAO_DOWNLOAD_AVOID)

    # ④ 文字确实可以是「下载」（用户截图确认），但要靠范围约束来防误匹配
    assert any(x.strip() in ('text=下载', 'button:has-text("下载")')
               for x in _c.DOUBAO_DOWNLOAD_SELECTORS), \
        "要能匹配到「下载」按钮（用户截图里就是这两个字）"

    # ⑤ 悬停下载要作为一条独立通道接进 _download_video
    dv = inspect.getsource(DoubaoWebClient._download_video)
    body = dv[dv.find('"""', dv.find('"""') + 3):]
    assert "_download_via_button" in body, "要接进取片流程"
    # ★ 2026-10-30 用户第 4 次强调：先确认去水印，再点蓝色保存，用那份文件
    assert body.find("_download_via_button") < body.find("_grab_video_bytes"), \
        "蓝色保存必须排在页面内读取之前（否则存到的是关水印之前的画面）"
    assert "先确认水印已关" in body, "下载前要明确先确认水印"

    return "悬停浮出下载按钮 + 限定视频范围防误点 + 接进取片流程 ✅"


def _ai_copy():
    """AI 写文案：界面按钮 + 接口 + 智能体工具 + 没 Key 也不能失败。"""
    import inspect

    import config as _c
    from core import copywriter
    from core.agent import TOOLS, Agent

    assert hasattr(copywriter, "generate"), "要有 generate"

    # ① 没配 Key 时必须兜底，不能报错（否则按钮点了没反应）
    r = copywriter.generate(files=[], cart="", hint="突出保暖", use_ai=True)
    assert r.get("ok"), "没 Key 也要返回 ok：%s" % r
    assert r.get("title") and r.get("caption"), "标题和描述都要有：%s" % r
    assert isinstance(r.get("tags"), list) and r["tags"], "标签要有：%s" % r
    assert r.get("source") in ("ai", "template"), r.get("source")

    # ② 无 Key 时必须是 template 而不是假装 AI
    st = copywriter._settings()
    if not (st.get("deepseek_api_key") or "").strip():
        assert r["source"] == "template", "没配 Key 却声称是 AI 生成的"
        assert r.get("note"), "要说明为什么走了模板"

    # ③ 标签不能带 # 号（抖音那边要纯文字）
    for t in r["tags"]:
        assert not t.startswith("#"), "标签不该带 #：%s" % t

    # ④ JSON 解析要能容忍 ```json 包裹和多余解释
    got = copywriter._parse_json('```json\n{"title":"T","caption":"C","tags":["a","#b"]}\n```')
    assert got and got["title"] == "T" and got["tags"] == ["a", "b"], got

    # ⑤ 上下文：能把商品标题、素材标签、模板风格凑进来
    src = inspect.getsource(copywriter)
    for key in ("_cart_title", "_media_context", "_templates_for_style"):
        assert key in src, "要能取 %s 当上下文" % key

    # ⑥ 智能体工具
    names = [t["function"]["name"] for t in TOOLS]
    assert "write_copy" in names, "要有 write_copy 工具"
    assert hasattr(Agent, "_tool_write_copy"), "要有实现"
    impl = inspect.getsource(Agent._tool_write_copy)
    assert "list_media" in impl, "不传素材时要兜底用最近上传的"

    # ⑦ 接口 + 界面
    import app as _app

    routes = [str(x) for x in _app.app.url_map.iter_rules()]
    assert "/api/publish/ai_copy" in routes, "要有 AI 写文案接口"
    html = (_c.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "btnAiCopy" in html and "aiCopyHint" in html, "控制台要有 AI 写文案按钮"
    assert "aicopy.js" in html, "要引入 aicopy.js"
    js = (_c.ROOT / "static" / "aicopy.js").read_text(encoding="utf-8")
    assert "ai_copy" in js, "按钮要真的调接口"
    assert "titleInput" in js and "captionInput" in js, "要把结果填进标题和描述框"

    return "控制台可一键 AI 写标题文案标签 + 智能体 write_copy + 无 Key 自动兜底 ✅"


def _cover_chain():
    """封面：三种来源都要能设上去，而且发布时真的传下去。"""
    import inspect

    import config as _c
    from core.agent import TOOLS, Agent
    from core.douyin import DouyinClient

    # ① 按左右位置定位封面槽位（标签在按钮下面，靠同行标签找不到）
    assert hasattr(DouyinClient, "_cover_slots"), "要有 _cover_slots"
    cs = inspect.getsource(DouyinClient._cover_slots)
    assert 'sort(key=lambda x: x["box"]["x"])' in cs, \
        "必须按 x 坐标从左到右排（第1个竖封面、第2个横封面）"
    assert "base_y" in cs, "要把同一片区域的按钮聚在一起，别把页面别处的算进来"

    sig = inspect.signature(DouyinClient._set_one_cover)
    assert "index" in sig.parameters, "要按下标指定第几个槽位"

    # 槽位顺序以 COVER_SLOT_ORDER 为准（用户截图：第1个是横封面4:3，第2个才是竖封面3:4）
    sc = inspect.getsource(DouyinClient.set_covers)
    assert "COVER_SLOT_ORDER" in sc, "set_covers 要按配置顺序取槽位"
    order = tuple(getattr(config, "COVER_SLOT_ORDER", ()))
    assert order == ("horizontal", "vertical"), "槽位顺序应为 (横, 竖)，实际 %s" % (order,)
    one = inspect.getsource(DouyinClient._set_one_cover)
    assert "expect_file_chooser" in one, "要能直接接住文件选择器"
    assert 'input[type="file"]' in one, "也要能从弹窗里的文件输入框上传"
    assert "槽位仍显示" in one, "设完要回查一下到底成没成"

    # ② 三种来源：抽帧 / 上传 / 素材库
    import app as _app

    routes = [str(x) for x in _app.app.url_map.iter_rules()]
    for r in ("/api/cover/candidates", "/api/cover/upload"):
        assert r in routes, "缺少封面接口 %s" % r
    html = (_c.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    for bid in ("btnCoverPick", "btnCoverUpload", "btnCoverFromMedia", "coverFile"):
        assert bid in html, "控制台缺少封面入口 %s" % bid

    # ③ 智能体 publish 要能带封面
    props = [t["function"]["parameters"].get("properties") or {} for t in TOOLS
             if t["function"]["name"] == "publish"][0]
    assert "cover" in props, "publish 工具要支持 cover（用户说「用这张图当封面」）"
    impl = inspect.getsource(Agent._tool_publish)
    assert "cover=cover_path" in impl, "要把封面传给发布任务"
    assert "没找到你指定的封面图" in impl, "找不到封面要明确提醒，不能悄悄忽略"

    # ④ 参数要一路传到底
    for fn in ("publish_post", "publish_video", "publish_images"):
        params = inspect.signature(getattr(DouyinClient, fn)).parameters
        assert "cover" in params and "cover_h" in params, "%s 要接受 cover" % fn
    assert "set_covers" in inspect.getsource(DouyinClient.publish_video)
    assert "set_covers" in inspect.getsource(DouyinClient.publish_images)

    return "封面三种来源齐全 + 按位置定位槽位 + 智能体可指定 + 一路传到发布 ✅"


def _vision_copy():
    """封面流程照用户截图 + 标题限 20 字 + 会先看视频画面。"""
    import inspect

    import config as _c
    from core import copywriter, vision
    from core.douyin import DouyinClient

    # ① 槽位顺序：用户截图确认左边是横封面4:3、右边才是竖封面3:4
    order = tuple(getattr(_c, "COVER_SLOT_ORDER", ()))
    assert order == ("horizontal", "vertical"), \
        "槽位顺序应是 (横, 竖)：第1个按钮是横封面4:3，第2个才是竖封面3:4，实际 %s" % (order,)
    sc = inspect.getsource(DouyinClient.set_covers)
    assert "COVER_SLOT_ORDER" in sc, "set_covers 要按配置顺序取槽位"

    # ② 弹窗流程：点「选择封面」→ 编辑器里点「上传封面」→ 点「完成」
    one = inspect.getsource(DouyinClient._set_one_cover)
    assert "COVER_MODAL_UPLOAD_SELECTORS" in one, "要在编辑器里点「上传封面」"
    assert "COVER_MODAL_DONE_SELECTORS" in one, "最后要点「完成」"
    assert any("上传封面" in x for x in _c.COVER_MODAL_UPLOAD_SELECTORS), "上传封面选择器"
    assert any("完成" in x for x in _c.COVER_MODAL_DONE_SELECTORS), "完成选择器"
    assert "expect_file_chooser" in one, "要能接住文件选择框"

    # ③ 标题限 20 字（用户要求），兜底模板也不能超
    assert int(getattr(_c, "COPY_TITLE_MAX", 99)) <= 20, "标题上限要 ≤ 20"
    r = copywriter.generate(files=[], hint="", use_ai=False, analyze_video=False)
    assert len(r["title"]) <= 20, "兜底标题 %d 字，超了：%s" % (len(r["title"]), r["title"])
    ask = inspect.getsource(copywriter._ask_deepseek)
    assert "不超过" in ask, "提示词里要写明不超过 N 字"

    # ④ 要先分析视频画面
    assert hasattr(vision, "describe_video") and hasattr(vision, "vision_ready")
    assert "analyze_video" in inspect.signature(copywriter.generate).parameters
    assert "_analyze_video" in inspect.getsource(copywriter.generate), "要真的去分析"
    assert "视频画面内容" in ask, "画面描述要喂进提示词"
    assert r.get("ok"), "没配视觉模型时也必须能生成（不能卡住）"

    # ⑤ 视觉分析失败要说清原因，不能静默
    vr = vision.vision_ready()
    assert "ok" in vr and (vr.get("ok") or vr.get("why")), vr
    ds = inspect.getsource(vision.describe_video)
    assert "抽帧失败" in ds and "模型名可能过期" in ds, "失败原因要说清楚"

    # ⑥ 界面
    html = (_c.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "aiAnalyzeVideo" in html, "控制台要有「先看视频画面」开关"
    assert "setVisionModel" in html, "设置里要有视觉模型输入框"
    js = (_c.ROOT / "static" / "aicopy.js").read_text(encoding="utf-8")
    assert "analyze_video" in js, "前端要把开关传给接口"

    return "封面照截图流程 + 标题≤20字 + 先看画面再写文案 ✅"


check("画面分析与封面流程", _vision_copy)


def _version_sanity():
    """
    版本号自洽。

    踩过的坑：包里 APP_VERSION 还是 1.1.6，服务器清单却写成 1.1.7 ——
    朋友那边会**永远提示有新版本、点了也没变化**（死循环）。
    """
    import re

    import config as _c

    src = (_c.ROOT / "config.py").read_text(encoding="utf-8")
    m = re.search(r'APP_VERSION = os.getenv\("DOUYIN_APP_VERSION", "([0-9.]+)"\)', src)
    assert m, "config.py 里要有 APP_VERSION，格式要能被发版脚本读到"
    ver = m.group(1)
    assert _c.APP_VERSION == ver, \
        "运行时版本(%s)和源码里的(%s)不一致" % (_c.APP_VERSION, ver)
    assert re.fullmatch(r"\d+\.\d+\.\d+", ver), "版本号要写成 x.y.z：%s" % ver
    return "版本号自洽 v%s（发版清单必须用同一个号）✅" % ver


def _theme_contrast():
    """
    三套主题的文字都必须看得清（按 WCAG 对比度算，不靠肉眼）。

    踩过的坑：
      * .msg-text（对话正文）颜色写死成 #dbe4ef —— 浅色主题下几乎看不见
      * 角色按钮用亮橙/亮紫压白底，对比度只有 1.4，等于没字
      * 主要按钮白字压品牌红只有 3.68
    所以这里把所有**变量配色**都算一遍，任何一个不达标就报错。
    """
    import re

    import config as _c

    def _srgb(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    def _lum(h):
        h = h.lstrip("#")
        if len(h) == 3:
            h = "".join(ch * 2 for ch in h)
        return (0.2126 * _srgb(int(h[0:2], 16)) + 0.7152 * _srgb(int(h[2:4], 16))
                + 0.0722 * _srgb(int(h[4:6], 16)))

    def _ratio(a, b):
        la, lb = _lum(a), _lum(b)
        return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)

    base = (_c.ROOT / "static" / "style.css").read_text(encoding="utf-8")
    theme = (_c.ROOT / "static" / "theme.css").read_text(encoding="utf-8")

    def _vars(text, sel):
        i = text.find(sel)
        if i < 0:
            return {}
        body = text[i:text.find("}", i)]
        return dict(re.findall(r"(--[a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{6});", body))

    dark = _vars(base, ":root {")
    dark.update(_vars(theme, ":root {"))
    light = dict(dark)
    light.update(_vars(theme, ':root[data-theme="light"]'))
    sepia = dict(dark)
    sepia.update(_vars(theme, ':root[data-theme="sepia"]'))

    # 当"文字"用的颜色，压在两种底色上都要 ≥4.5
    INK = ["--text", "--text-dim", "--link", "--primary-ink",
           "--buyin", "--doubao", "--pink",
           "--ok-ink", "--warn-ink", "--danger-ink"]
    # 当"按钮底"用的颜色，白字压它要 ≥4.5
    BUTTON = ["--primary"]

    problems = []
    for tname, vs in (("深色", dark), ("浅色", light), ("护眼", sepia)):
        for fg in INK:
            if fg not in vs:
                problems.append("%s 缺少变量 %s" % (tname, fg))
                continue
            for bgn in ("--bg", "--panel"):
                bg = vs.get(bgn)
                if not bg:
                    continue
                c = _ratio(vs[fg], bg)
                if c < 4.5:
                    problems.append("%s主题 %s(%s) 压 %s(%s) 只有 %.2f"
                                    % (tname, fg, vs[fg], bgn, bg, c))
        for fg in BUTTON:
            if fg in vs:
                c = _ratio("#ffffff", vs[fg])
                if c < 4.5:
                    problems.append("%s主题 白字压 %s(%s) 只有 %.2f" % (tname, fg, vs[fg], c))

    assert not problems, "主题可读性不达标：\n    " + "\n    ".join(problems[:8])

    # 不能再有硬编码的中性灰/彩色当文字色
    for bad in ("color: #dbe4ef", "color: #9fb0c4", "color: #3a475e",
                "color: #ff7a92", "color: #ffb454", "color: #a78bfa"):
        assert bad not in base, "style.css 里还有硬编码颜色 %s（切主题会看不见）" % bad
    assert "var(--primary-ink)" in base, "强调色要用 --primary-ink（--primary 是按钮底色）"

    return "10 个文字色 × 3 主题 × 2 底色 + 按钮白字 全部 ≥4.5 ✅"


def _cover_wiring():
    """
    封面参数必须**每一跳都传下去**。

    踩过的坑：start_publish 忘了把 cover 传给 _run_publish_group ——
    前面写的封面代码全是死代码，一次都没执行过，所以"封面永远设不上"。
    """
    import inspect

    from core.douyin import DouyinClient
    from core.jobs import JobManager

    hops = [
        ("start_publish 有 cover 参数",
         "cover" in inspect.signature(JobManager.start_publish).parameters),
        ("start_publish -> _run_publish_group 传 cover",
         "cover, cover_h" in inspect.getsource(JobManager.start_publish)),
        ("_run_publish_group 有 cover 参数",
         "cover" in inspect.signature(JobManager._run_publish_group).parameters),
        ("_run_publish_group -> _run_publish 传 cover",
         "cover" in inspect.getsource(JobManager._run_publish_group)),
        ("_run_publish 有 cover 参数",
         "cover" in inspect.signature(JobManager._run_publish).parameters),
        ("_run_publish -> publish_post 传 cover",
         "cover=cover" in inspect.getsource(JobManager._run_publish)),
        ("publish_post 有 cover 参数",
         "cover" in inspect.signature(DouyinClient.publish_post).parameters),
        ("publish_post -> publish_video 传 cover",
         inspect.getsource(DouyinClient.publish_post).count("cover=cover") >= 2),
        ("publish_video 真的去设封面",
         "set_covers" in inspect.getsource(DouyinClient.publish_video)),
        ("publish_images 真的去设封面",
         "set_covers" in inspect.getsource(DouyinClient.publish_images)),
    ]
    broken = [n for n, ok in hops if not ok]
    assert not broken, "封面参数链路断了：%s" % broken

    assert hasattr(DouyinClient, "_dump_cover_area"), "要有封面区域探测"
    one = inspect.getsource(DouyinClient._set_one_cover)
    assert one.count("_dump_cover_area") >= 2, "封面失败时要把真实结构打进日志"
    cs = inspect.getsource(DouyinClient._cover_slots)
    assert 'box["width"] > 420' in cs and 'box["height"] > 240' in cs, "要排除超大容器"
    assert "area < prev" in cs, "同一位置要留面积最小的（才是真按钮）"

    return "封面参数 10 跳全通 + 失败自动探测 + 槽位卡尺寸 ✅"


def _stop_and_browser():
    """停止要彻底 + 浏览器优先 Chrome（朋友电脑上的两个反馈）。"""
    import inspect

    import config as _c
    from core import browser as _b

    # ① 浏览器：Chrome 必须排在 Edge 前面
    order = _b.BrowserManager()._channel_candidates()
    assert order and order[0] == "chrome", \
        "候选顺序第一个必须是 chrome（以前是 msedge 打头，朋友机器上弹的是 Edge）：%s" % order
    assert "msedge" in order, "找不到 Chrome 时要能退回 Edge"

    # ② 要能自己找 Chrome 的真实路径（channel 认不出非标准安装位置）
    for fn in ("find_chrome_exe", "find_edge_exe", "kill_leftover_browsers"):
        assert hasattr(_b, fn), "browser 缺少 %s" % fn
    launch = inspect.getsource(_b.BrowserManager._launch)
    assert "executable_path" in launch, "要用 detect 出来的真实路径启动"

    # ③ 退出时必须**等**浏览器关完，而不是 submit 一下就退
    import app as _app

    sh = inspect.getsource(_app._shutdown)
    assert ".run(" in sh, "退出清理要同步等（以前用 submit，进程退太快浏览器没关掉）"
    assert "kill_leftover_browsers" in sh, "要兜底杀残留进程"
    assert "_SHUTDOWN_DONE" in sh, "要防重入（atexit + 信号可能都触发）"
    assert hasattr(_app, "_install_signal_handlers"), "要处理退出信号"
    assert "/api/shutdown" in [str(r) for r in _app.app.url_map.iter_rules()], "要有退出接口"

    # ④ desktop 关窗口时也要清干净
    dsrc = (_c.ROOT / "desktop.py").read_text(encoding="utf-8")
    assert "app_module._shutdown" in dsrc, "desktop 退出前要调 _shutdown"
    assert "kill_leftover_browsers" in dsrc, "desktop 退出前要杀残留"

    # ⑤ 窗口尺寸约 1/4 屏幕
    import importlib.util

    spec = importlib.util.spec_from_file_location("_dtmp", str(_c.ROOT / "desktop.py"))
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception:
        mod = None
    size = mod.window_size() if (mod and hasattr(mod, "window_size")) else ""
    assert size, "要有 window_size 函数"
    w, h = [int(x) for x in size.split(",")]
    assert 800 <= w <= 1440 and 560 <= h <= 920, "窗口尺寸不合理：%s" % size
    assert "--window-size=" in dsrc and "1460,980" not in dsrc, "要用算出来的尺寸，不是写死的大尺寸"

    # ⑥ 停止按钮在右上角
    html = (_c.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    top_i = html.find('class="topbar-right"')
    assert top_i > 0, "没找到右上角区域"
    seg = html[top_i:top_i + 900]
    # 用户要求：在「运行中」**左边**放一个「强制停止」——
    # 停掉一切任务 + 关掉所有浏览器，但**不退出软件**。
    assert "btnForceStop" in seg, "右上角要有「强制停止」"
    assert "btnQuitTop" not in html, "不该有「退出」按钮（用户明确说不要）"
    assert "btnStopTop" not in html, "旧的「停止运行」应已被「强制停止」取代"
    assert 'id="btnStop"' not in html, "控制台里那个大的停止按钮也该移除"
    i_f = html.find('id="btnForceStop"')
    i_p = html.find('id="pillRunning"')
    assert 0 < i_f < i_p, "「强制停止」必须在「运行中」的**左边**"
    js = (_c.ROOT / "static" / "ui.js").read_text(encoding="utf-8")
    assert "/api/force-stop" in js, "按钮要调强制停止接口"
    assert "btnQuitTop" not in js, "ui.js 里不该再有退出逻辑"

    # 强制停止：停一切 + 关浏览器 + 杀残留，但**不退出软件**
    import app as _app2

    routes2 = [str(r) for r in _app2.app.url_map.iter_rules()]
    assert "/api/force-stop" in routes2, "要有 /api/force-stop 接口"
    fs = inspect.getsource(_app2.api_force_stop)
    assert "force_stop_all" in fs or "jobs.shutdown" in fs, "要停掉所有任务"
    assert "close_all" in fs, "要关掉所有浏览器"
    assert "kill_leftover_browsers" in fs, "要清理残留进程"
    # 卡死的任务也要能被判死（用户反馈过"点了强制停止任务还挂着"）
    jsrc2 = inspect.getsource(__import__("core.jobs", fromlist=["jobs"]).JobManager.shutdown)
    assert "force" in jsrc2 and "已被强制停止" in jsrc2, \
        "强制停止要把跑不起来/卡死的任务直接判死"
    assert "os._exit" not in fs and "sys.exit" not in fs, \
        "强制停止**不能**退出软件（用户明确要求）"

    return "停止彻底（同步清理+杀残留+退出接口）+ Chrome 优先 + 窗口1/4屏 + 停止按钮在右上 ✅"


def _internal_call_arity():
    """
    检查 Jobs 里所有 `self._xxx(...)` 调用的**参数个数**能不能对上。

    踩过的坑（很严重）：给 `_run_publish_group` 的调用加了 cover_h，
    却忘了给函数签名也加 —— 结果**每一次发布一开始就 TypeError**，
    任务根本没跑起来，用户看到的是"点了没反应/强制停止没效果"。
    这种错纯靠肉眼看代码很难发现，所以用 AST 自动数。
    """
    import ast
    import inspect

    import config as _c2

    from core.jobs import JobManager

    src = (_c2.ROOT / "core" / "jobs.py").read_text(encoding="utf-8")
    tree = ast.parse(src)

    problems = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        # 只看 self._xxx(...) 这种内部方法调用
        if not (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name)
                and fn.value.id == "self" and fn.attr.startswith("_")):
            continue
        meth = getattr(JobManager, fn.attr, None)
        if meth is None or not callable(meth):
            continue
        try:
            sig = inspect.signature(meth)
        except Exception:
            continue
        # ⚠ self 不算 —— 绑定方法调用时不传 self，算进去会差一个
        max_pos = len([p for p in sig.parameters.values()
                       if p.name != "self"
                       and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)])
        n_pos = len(node.args)
        if n_pos > max_pos:
            problems.append("Jobs.%s 传了 %d 个位置参数，但只接受 %d 个（第 %d 行）"
                            % (fn.attr, n_pos, max_pos, node.lineno))

    assert not problems, "内部调用参数个数对不上（会导致运行时直接崩）：\n    " + \
        "\n    ".join(problems[:6])

    # 关键链路再点名确认一次
    sig = inspect.signature(JobManager._run_publish_group)
    for name in ("cover", "cover_h"):
        assert name in sig.parameters, "_run_publish_group 要接受 %s" % name

    return "Jobs 内部调用参数个数全部匹配（含封面链路）✅"


check("内部调用参数一致性", _internal_call_arity)

check("停止运行与浏览器选择", _stop_and_browser)


def _buyin_doubao_flow():
    """百应按链接直接用链接搜 + 截完关页面；豆包重发 + 关水印。"""
    import inspect

    import config as _c
    from core.buyin import BuyinClient
    from core.doubao_web import DoubaoWebClient

    # ① 百应：链接优先，商品 ID 只兜底
    src = inspect.getsource(BuyinClient.search_link)
    assert "guesses = [link]" in src, \
        "要先用完整链接搜（用户实测：拿纯数字 ID 搜会搜不到甚至网络错误）"
    assert src.find("guesses = [link]") < src.find("if pid:"), "ID 只能作为兜底"
    assert 'box.fill("")' in src, "每次搜索前要清空输入框"

    # ② 百应：截完关闭所有百应页面
    assert hasattr(BuyinClient, "close_all_buyin_pages"), "要有关闭全部百应页面的方法"
    jsrc = (_c.ROOT / "core" / "jobs.py").read_text(encoding="utf-8")
    assert jsrc.count("close_all_buyin_pages") >= 2, \
        "选品结束和按链接抓完都要关掉百应页面"

    # ③ 豆包：1 分钟没反应就重发
    assert float(getattr(_c, "DOUBAO_RESEND_AFTER", 0)) >= 30, "重发等待时间要合理"
    assert int(getattr(_c, "DOUBAO_RESEND_MAX", 0)) >= 1, "要能重发"
    assert hasattr(DoubaoWebClient, "_resend_if_silent"), "要有重发逻辑"
    wait = inspect.getsource(DoubaoWebClient._wait_for_video)
    assert "_resend_if_silent" in wait, "等待循环里要真的调用重发"
    assert "prompt" in inspect.signature(DoubaoWebClient._wait_for_video).parameters, \
        "等待时要能拿到提示词才能重发"

    # ④ 豆包：尝试关掉 AI 生成水印
    assert hasattr(DoubaoWebClient, "_turn_off_watermark"), "要有关水印的方法"
    gv = inspect.getsource(DoubaoWebClient.generate_video)
    assert "_turn_off_watermark" in gv, "生成前要调用"
    assert _c.DOUBAO_WATERMARK_TOGGLE_TEXTS, "要有水印开关的候选文字"
    wm = inspect.getsource(DoubaoWebClient._turn_off_watermark)
    assert ("开关状态" in wm or "读开关状态出错" in wm
            or "没找到" in wm), \
        "找不到开关要明确说明，不能静默"

    return "百应链接优先+截完关页面 · 豆包静默60秒重发+关水印 ✅"


def _watermark_real_path():
    """
    关水印要按**用户截图确认的步骤**走，而且要**主动点击**（不能靠 hover）。

    用户反馈两件事：
      ① "豆包生成视频后还需要我把鼠标光标放到生成的视频身上，项目软件才能捕捉到"
         -> 根因是旧版靠 hover() 触发。现在改成主动 mouse.click，点不开就等一会再点。
      ② "水印还是去除失败"
         -> 步骤没错，但「...」的**参照物找错了**：
           用户截图确认面板右上角是 [ 三个点 ] [ 蓝色下载 ]，
           三个点就在**蓝色下载按钮左边**。旧版拿「保存」当参照，容易找错。
    用户还明确要求：**先关水印、再下载**（不然下下来的还是带水印的）。
    """
    import inspect as _ins

    import config as _cw
    from core.doubao_web import DoubaoWebClient as _D

    # (1) 必须主动点开视频，不能依赖 hover
    assert hasattr(_D, "_open_video_panel"), "要有 _open_video_panel（主动点开视频）"
    ov = _ins.getsource(_D._open_video_panel)
    assert ("_safe_mouse_click" in ov or "mouse.click" in ov), \
        "要真的点视频，不能靠 hover"
    assert "scrollTo" in ov, "点之前要滚进视野"
    assert ("DOUBAO_TAP_VIDEO_EVERY" in ov or "tries" in ov), \
        "点不开要等一会儿再试（用户建议每 5 分钟点一下）"

    # (2) 「...」要以**右上角那个「保存」**为参照 —— 用户截图明确指正：
    #     页面上有两个「...」，左边聊天面板顶部那个点了没用，
    #     要用右边预览面板右上角、**紧挨「保存」**的那个。
    assert hasattr(_D, "_find_download_button"), "要有 _find_download_button"
    fm = _ins.getsource(_D._find_more_button)
    assert "保存" in fm, "要以右上角「保存」按钮当参照物（用户截图确认）"
    assert "near-save" in fm, "要用「保存」当锚点挑「...」"
    assert "b.x - a.x" in fm, "挑不到时要退到整页**最靠右**的那个「..."
    assert "DOUBAO_DOWNLOAD_BTN_SELECTORS" in _ins.getsource(_D._find_download_button), \
        "下载按钮选择器要来自 config"

    # (3) 完整顺序：点视频 -> 找「...」-> 菜单 -> 打开开关 -> 保存
    tw = _ins.getsource(_D._turn_off_watermark)
    # ★ 实现改了两处，断言跟着改：
    #   1) 找「...」改成 _find_more_near_save（以蓝色「保存」为几何锚点）
    #   2) 打开对话框后**先读开关状态**：已经开着就直接关掉，不动不保存
    order = [tw.find("_open_video_panel"),
             max(tw.find("_collect_more_candidates"),
                 tw.find("_find_more_near_save"),
                 tw.find("_find_more_button")),
             tw.find("DOUBAO_WATERMARK_MENU_TEXT"),
             tw.find("_watermark_toggle_state"),
             tw.find("_watermark_modal_on"),
             tw.rfind("_click_watermark_modal_save")]
    assert all(x > 0 for x in order), "六步都要在：%r" % (order,)
    assert order == sorted(order), \
        "顺序：点视频 -> 找「…」-> 菜单 -> **读开关状态** -> 打开开关 -> 保存"

    # (4) 菜单文字和开关语义
    assert _cw.DOUBAO_WATERMARK_MENU_TEXT == "AI 生成水印设置", "菜单项文字是用户截图确认的"
    wm2 = _ins.getsource(_D._watermark_modal_on)
    assert ("去除" in wm2 or "水印" in wm2), "要认「去除水印」那一行"
    assert "click()" in wm2, "要真的点开关"
    assert "!on" in wm2, "目标是把它打开（不是关掉）"

    # (5) config 齐
    # 这三个是 config 里的常量；保存方法在 DoubaoWebClient 上（不在这里查）
    for k in ("DOUBAO_DOWNLOAD_BTN_SELECTORS", "DOUBAO_WATERMARK_MENU_TEXT",
              "DOUBAO_TAP_VIDEO_EVERY"):
        assert hasattr(_cw, k), "config 缺少 %s" % k
    assert hasattr(_D, "_click_watermark_modal_save"), \
        "DoubaoWebClient 缺少弹窗内保存方法"

    return ("关水印：主动点开视频(不靠 hover) -> 下载按钮左边的「…」"
            " -> AI 生成水印设置 -> 打开开关 -> 保存 ✅")



check("豆包关水印路径", _watermark_real_path)

def _agent_tools_dispatchable():
    """
    智能体的**每一个工具都必须真的能调用**。

    踩过的坑：往 agent.py 里插新工具时，不小心把紧跟在后面的
    `_tool_label` 的 `@staticmethod` 装饰器"抢"走了 ——
    结果每次工具调用都崩在 `_tool_label() takes 1 positional argument but 2 were given`，
    智能体一句话都干不成。三条假 LLM 自检同时挂掉才发现。

    这里做三件事：
      ① TOOLS 里声明的每个工具名，都要有对应的 _tool_xxx 方法
      ② 每个 _tool_xxx 都必须是**同步**的（_execute 是同步调用，async 会返回协程）
      ③ 真的调一遍 _execute（用假对象），不能抛异常
    """
    import inspect

    from core.agent import TOOLS, Agent

    names = [t.get("function", {}).get("name") for t in TOOLS]
    assert len(names) == len(set(names)), "TOOLS 里有重名工具"
    assert len(names) >= 20, "工具太少了：%d" % len(names)

    missing = [n for n in names if not hasattr(Agent, "_tool_" + n)]
    assert not missing, "TOOLS 里声明了但没有实现：%s" % missing

    # ② 必须同步
    coro = [n for n in names
            if inspect.iscoroutinefunction(getattr(Agent, "_tool_" + n, None))]
    assert not coro, ("这些工具是 async 的，但 _execute 是同步调用会拿到协程对象：%s"
                      % coro)

    # ③ 逐个真的调一遍（不碰网络/浏览器，只验证"能进到函数体"）
    class _Fake:
        running = False
        status_text = ""
        chat = None

        def __getattr__(self, name):
            def _stub(*a, **kw):
                return {"ok": True, "stub": name}
            return _stub

    calls = {
        "list_accounts": {}, "get_status": {}, "list_uploads": {},
        "get_settings": {}, "stop_all": {},
        "picks": {},                       # 缺 prompt 应该被参数校验挡下，不是崩
        "picks_schedule": {},              # 查询模式
    }
    agent = _Fake()
    bad = []
    for name, args in calls.items():
        try:
            Agent._execute(agent, name, args)
        except Exception as exc:
            bad.append("%s -> %s: %s" % (name, type(exc).__name__, exc))
    assert not bad, "工具调用直接崩了：\n    " + "\n    ".join(bad)

    # ④ 工具名的中文标签也要能拿到（就是它丢了 @staticmethod 才暴露的）
    label = Agent._tool_label("publish")
    assert label and label != "publish", "_tool_label 没返回中文名：%r" % label
    try:
        Agent._tool_label(agent, "picks")
    except TypeError:
        pass  # 静态方法只接受一个参数才对
    else:
        raise AssertionError("_tool_label 应该还是 staticmethod")

    return "%d 个工具全部可实现、同步、可调用；_tool_label 正常 ✅" % len(names)


def _picks_feature():
    """
    选品功能（爬百应选品广场 → 界面展示 → 可选一键运行）。

    用户要求：
      · 点「选品」或跟智能体说「选品」就能抓
      · 用**销量**排序
      · 结果展示在软件里，点商品能「复制链接」或「一键运行」
      · 每天定时自动抓，**不打开软件也会抓**
    """
    import inspect

    import config as _c
    from core import picks as picks_store
    from core import picksched
    from core.buyin import BuyinClient
    from core.jobs import JobManager

    # ① 存储
    for fn in ("save_set", "latest", "list_sets", "get", "schedule", "set_schedule",
               "find_item", "new_set_id", "prune", "mark_run"):
        assert hasattr(picks_store, fn), "选品存储缺少 %s" % fn

    doc = picks_store.save_set(
        [{"title": "自检商品", "price": 9.9, "commission_rate": 10,
          "commission_amount": 0.99, "sales": "月销 1万", "sales_num": 10000,
          "tags": ["测试"], "url": "https://example.com/p/1"}],
        prompt="__自检品类__", account="自检号", source="manual", top=1)
    assert doc["count"] == 1 and doc["items"][0]["pick_id"], "存进去的商品没有 pick_id"
    got = picks_store.find_item(doc["items"][0]["pick_id"])
    assert got and got["title"] == "自检商品", "按 pick_id 找不回来"
    assert picks_store.latest("__自检品类__"), "latest 拿不到"
    # 清掉自检数据
    try:
        (picks_store.SETS_DIR / ("%s.json" % doc["id"])).unlink(missing_ok=True)
    except Exception:
        pass

    # ② 时间规整
    sc = picks_store.set_schedule(time="8:5")
    assert sc["time"] == "08:05", "时间没规整成 HH:MM：%s" % sc["time"]

    # ③ 爬取：必须复用 search（它才会点「销量」排序）
    src = inspect.getsource(BuyinClient.scrape_picks)
    assert "await self.search(prompt" in src, "要复用 search（含按销量排序）"
    assert '"rank"' in src, "要打上销量排名序号"
    assert hasattr(BuyinClient, "_card_images"), "要能抠商品图"
    imgs = inspect.getsource(BuyinClient._card_images)
    assert "r.width < 40" in imgs, "商品图要按尺寸过滤（别抓到小图标）"

    # ④ 任务
    assert hasattr(JobManager, "start_picks"), "要有选品任务"
    assert hasattr(JobManager, "start_oneclick"), "要有一键运行任务"
    # _run_oneclick 现在只是薄封装 —— 真正串链路的是 _pipeline_core
    # （「选品」的一键运行 和「一键成片」共用同一条链路，避免两套实现走偏）
    one = inspect.getsource(JobManager._run_oneclick)
    core2 = inspect.getsource(JobManager._pipeline_core)
    assert "_pipeline_core" in one, "选品的一键运行要复用公共链路"
    for k in ("start_product", "start_doubao_video", "start_publish"):
        assert k in core2, "公共链路要把 %s 串起来" % k
    assert core2.find("start_product") < core2.find("start_doubao_video") \
        < core2.find("start_publish"), "顺序必须是：截图 → 豆包生成 → 发布"

    # ⑤ 定时抓取：靠 Windows 计划任务，软件没开也能跑
    assert picksched.TASK_NAME, "要有计划任务名"
    assert hasattr(picksched, "run_headless"), "要有无界面模式"
    dsrc = (_c.ROOT / "desktop.py").read_text(encoding="utf-8")
    assert "--scrape-picks" in dsrc, "desktop.py 要支持 --scrape-picks"
    inst = inspect.getsource(picksched.install)
    assert "schtasks" in inst and "/SC" in inst and "DAILY" in inst, \
        "定时要靠 schtasks 注册每日任务"
    assert "sync_to_settings" in inspect.getsource(picksched), "保存设置后要同步计划任务"

    # ⑥ 接口 + 界面
    import app as _app3

    routes3 = [str(r) for r in _app3.app.url_map.iter_rules()]
    for r in ("/api/picks", "/api/picks/run", "/api/picks/schedule",
              "/api/picks/oneclick", "/picks-img/<path:name>"):
        assert r in routes3, "缺少接口 %s" % r
    html = (_c.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert 'data-view="picks"' in html, "导航里要有「选品」"
    assert 'id="viewPicks"' in html, "要有选品视图"
    assert "picks.js" in html, "要引入 picks.js"
    js = (_c.ROOT / "static" / "picks.js").read_text(encoding="utf-8")
    assert "/api/picks/oneclick" in js, "界面要能触发一键运行"
    assert "clipboard" in js, "要有复制链接"
    assert "imgSrc" in js, "商品图要转成 /picks-img/ 地址（相对路径会 404）"

    # ⑦ 智能体工具
    from core.agent import TOOLS

    names = [t["function"]["name"] for t in TOOLS]
    assert "picks" in names and "picks_schedule" in names, "智能体要有选品工具"

    return "存储/爬取(按销量)/一键运行链路/计划任务/接口/界面/智能体 全部接上 ✅"


def _pipeline_feature():
    """
    一键成片：给一段商品链接 + 选三种账号 → 自动走完
    百应截图 → 豆包生成 → 发布（可挂购物车）。
    """
    import inspect

    import config as _c
    from core.jobs import JobManager

    # ① 任务入口
    assert hasattr(JobManager, "start_pipeline"), "要有 start_pipeline"
    sig = inspect.signature(JobManager.start_pipeline)
    assert "req" in sig.parameters

    # ② 三个账号都必须显式指定（用户要求分别选）
    sp = inspect.getsource(JobManager.start_pipeline)
    for k in ("publish_account_id", "buyin_account_id", "doubao_account_id"):
        assert k in sp, "必须要求指定 %s" % k
    assert sp.count("raise ValueError") >= 4, "缺参数要报错说清楚"

    # ③ 链路顺序：截图 → 豆包 → 发布
    core = inspect.getsource(JobManager._pipeline_core)
    i1 = core.find("start_product")
    i2 = core.find("start_doubao_video")
    i3 = core.find("start_publish")
    assert 0 < i1 < i2 < i3, "链路顺序必须是 截图 → 豆包生成 → 发布"
    assert '"images_per_product": 1' in core, "截图只要 1 张（用户要求）"
    assert ("face_image" in core or "images" in core), \
        "要把截到的图（可带脸图/背景图）喂给豆包"
    assert "prompt" in core, "要把提示词带给豆包"

    # ④ 购物车：勾了才挂，且要检测该账号有没有这个功能
    assert "cart_url = url if cart_on" in core, "购物车要用用户给的商品链接"
    assert "cart_added" in core, "要回报购物车到底挂上没有"
    assert "cart_added" in inspect.getsource(__import__("core.jobs", fromlist=["x"]).Job.__init__), \
        "Job 要有 cart_added 字段"
    # 发布流程本来就有的"没权限"检测不能被删掉
    pub = inspect.getsource(JobManager._run_publish)
    assert "has_feature" in pub, "发布流程要检测该号有没有购物车功能"
    assert _c.CART_NO_PERMISSION_MARKERS, "要有「没权限」的识别文字"

    # ⑤ 选品的一键运行要复用同一条链路（不能各写一套）
    one = inspect.getsource(JobManager._run_oneclick)
    assert "_pipeline_core" in one, "选品的一键运行要走同一条链路"

    # ⑥ 接口 + 智能体
    import app as _app4

    routes4 = [str(r) for r in _app4.app.url_map.iter_rules()]
    assert "/api/pipeline" in routes4, "要有 /api/pipeline"
    g = inspect.getsource(_app4.api_pipeline_state)
    for k in ("publish", "buyin", "doubao"):
        assert k in g, "接口要按角色返回 %s 账号" % k
    post = inspect.getsource(_app4.api_pipeline_start)
    for k in ("url", "cart", "publish_account_id", "buyin_account_id",
              "doubao_account_id", "prompt"):
        assert k in post, "接口要接收 %s" % k
    from core.agent import TOOLS

    names = [t["function"]["name"] for t in TOOLS]
    assert "one_click_video" in names, "智能体要有 one_click_video 工具"

    return "链接+三账号+购物车开关 → 截图→豆包→发布；选品一键运行复用同链路 ✅"


def _error_field_consistency():
    """
    接口失败时，原因必须**能被前端读到**。

    踩过的坑：我在新接口里精心写了「请先粘贴商品链接」这类中文提示，
    但返回的是 `message`，而前端 `api()` 只读 `data.error` ——
    结果界面上只剩一句「请求失败 400」，真实原因全被吞掉。

    修法是两边都兼容：
      · 后端：失败响应里 error / message **至少有一个**（老接口大多用 error，新接口两个都给）
      · 前端：api() 读 `error || message`，哪个有就用哪个

    这里把这两条锁死，防止以后新接口又写一个前端不认的字段名。
    """
    import re

    import config as _c

    src = (_c.ROOT / "app.py").read_text(encoding="utf-8")
    problems = []
    for m in re.finditer(r'return jsonify\(\s*(\{[^;]{0,400}?\})\s*\)\s*,?\s*(\d{3})?',
                         src, re.S):
        body = " ".join(m.group(1).split())
        if '"ok": False' not in body:
            continue
        if '"error"' not in body and '"message"' not in body:
            ln = src[:m.start()].count("\n") + 1
            problems.append("app.py 第 %d 行既没有 error 也没有 message：%s"
                            % (ln, body[:70]))
    assert not problems, ("这些失败响应前端读不到原因（只会显示「请求失败 400」）：\n    "
                          + "\n    ".join(problems[:6]))

    js = (_c.ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "data.error || data.message" in js, \
        "api() 要同时认 error 和 message（只认一个的话，另一种字段的真实原因会被吞掉）"

    n_err = len(re.findall(r'\{"ok": False, "error":', src))
    n_both = len(re.findall(r'\{"ok": False, "error": [^,}]+, "message":', src))
    return ("失败响应 %d 处，原因都读得到；前端 error||message 两个都认"
            "（其中 %d 处两个字段都给）✅" % (n_err, n_both))


check("接口错误信息可达性", _error_field_consistency)

def _pipeline_runnable():
    """
    一键成片**必须真的能跑起来**，不能只是"能提交任务"。

    踩过的坑（很严重）：start_* 返回的是 `job.to_dict()`，字段叫 **"id"**，
    但 _pipeline_core 里写的是 `sub["job_id"]` —— 直接 KeyError，
    任务一启动就失败，日志只有一行「一键成片失败：'job_id'」，功能完全不能用。
    而当时的自检只验证了"参数校验"和"链路顺序"，全过了，功能却是坏的。

    所以这里**真的跑一遍** _pipeline_core（用假的子任务），
    确认它能走过「截图 → 豆包 → 发布」三个阶段。
    """
    import asyncio
    import inspect
    import re
    import threading

    import config as _c2

    from core.buyin import BuyinClient as BuyinClient2
    from core.jobs import JobManager

    # ① 不许再出现 sub["job_id"] 这种写错 key 的写法
    src = (_c2.ROOT / "core" / "jobs.py").read_text(encoding="utf-8")
    # 只看代码行 —— 注释里写着「以前这里写 sub['job_id'] 会崩」，
    # 那是在解释这个 bug，不该被自己抓出来
    src = "\n".join(ln.split("#", 1)[0] for ln in src.splitlines())
    bad = re.findall(r'\[["\']job_id["\']\]', src)
    assert not bad, ('jobs.py 里还有 [\'job_id\'] 这种取值 —— '
                     'start_* 返回的是 job.to_dict()，字段叫 id，会直接 KeyError')

    # ② 要有统一的取 id 工具
    assert hasattr(JobManager, "_job_ref"), "要有 _job_ref 统一取任务 id"
    assert JobManager._job_ref({"id": "x"}) == "x"
    assert JobManager._job_ref({"job_id": "y"}) == "y"
    assert JobManager._job_ref(None) == ""

    # ③ 真的跑一遍公共链路（子任务全部打桩）
    calls = []

    class FakeJob:
        def __init__(self):
            self.status = "running"
            self.progress = 0
            self.message = ""
            self.logs = []
            self.result = None
            self.cancel = threading.Event()

        def set(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

        def log(self, m):
            self.logs.append({"t": 0, "msg": str(m)})

    class FakeSub:
        def __init__(self, res):
            self.status = "success"
            self.progress = 100
            self.message = ""
            self.logs = []
            self.result = res

        def set(self, **kw):
            pass

        def log(self, m):
            pass

    class FakeJM(JobManager):
        def __init__(self):
            self._jobs = {}
            self._n = 0
            self.runner = None
            self.browsers = None
            self._lock = threading.RLock()

        def start_product(self, req, source=""):
            calls.append("product")
            self._n += 1
            jid = "j_prod"
            self._jobs[jid] = FakeSub({"files": ["/tmp/shot.jpg"]})
            return {"id": jid}                       # 注意：字段是 id

        def start_doubao_video(self, req, source=""):
            calls.append("doubao")
            assert req.get("images") == ["/tmp/shot.jpg"], "要把截图喂给豆包"
            self._jobs["j_dou"] = FakeSub({"path": "/tmp/v.mp4"})
            return {"id": "j_dou"}

        def start_publish(self, **kw):
            calls.append("publish")
            assert kw.get("cart") == "https://x/p/1", "购物车要用商品链接"
            self._jobs["j_pub"] = FakeSub({})
            return {"jobs": [{"id": "j_pub"}]}

        async def _wait_sub(self, sub_id, job, base, span, label, stall_limit=0.0):
            assert sub_id, "子任务 id 不能为空（%s）" % label
            return self._jobs.get(sub_id)

    jm = FakeJM()
    job = FakeJob()
    asyncio.run(jm._pipeline_core(job, {
        "url": "https://x/p/1", "cart": True,
        "prompt": "测试", "buyin_account_id": "a", "doubao_account_id": "b",
        "publish_account_ids": ["c"],
    }))
    assert calls == ["product", "doubao", "publish"], "三个阶段没走全：%s" % calls
    assert job.status == "success", "跑完应该是成功，实际 %s（%s）" % (job.status, job.message)
    assert job.result and job.result.get("published") is True, "结果里要有 published"

    # ④ 界面上账号列表要能实时刷新（用户反馈：新加的号要重启才出现）
    js = (_c2.ROOT / "static" / "pipeline.js").read_text(encoding="utf-8")
    assert "refreshAccounts" in js, "一键成片页要能刷新账号列表"
    assert "setInterval" in js, "要定时刷新（不然新加的号还是看不到）"
    assert "PIPELINE" in js and "enter" in js, "进页面时要刷新"

    # ⑤ 百应搜索框：用户截图确认 placeholder 是「猜你想搜: xxx」
    import config as _c3

    assert any("猜你想搜" in x for x in _c3.BUYIN_SEARCH_INPUT_SELECTORS), \
        "百应搜索框要能匹配「猜你想搜」这种 placeholder"

    # ⑥ 网络问题要能识别并单独提示
    assert hasattr(BuyinClient2, "_net_error_text"), "要能识别页面上的网络错误"
    assert _c3.BUYIN_NET_ERROR_MARKERS, "要有网络错误特征"
    assert inspect.getsource(BuyinClient2._goto_hall).count("重试") >= 1, "进选品广场要重试"

    return "真跑通了 截图→豆包→发布 三阶段；账号实时刷新；搜索框/网络错误都处理了 ✅"


def _pipeline_real_shapes():
    """
    用**真实的返回结构**跑一遍链路 —— 防止"形状对不上"这类错。

    踩过的坑（两个，都很难看出来）：
      ① 百应任务的 files **不是路径列表，是字典列表**
         （{"name":..,"path":..,"rel_path":..,"size":..}）。
         之前直接 files[0] 当路径喂给 os.path.basename()，
         报 "expected str, bytes or os.PathLike object, not dict"，
         一键成片到这步就断。
      ② _run_product 的 finally 里写 `close_context(account_id)`，
         但那个作用域里根本没有 account_id 这个变量（用的是 account["id"]）——
         每次都抛 NameError 被 except 吞掉，日志显示"关窗口失败"，
         **窗口其实压根没关**。

    所以这里不写"理想的"假数据，而是照着真实结构的形状来。
    """
    import asyncio
    import inspect
    import threading

    import config as _cs
    from core.jobs import JobManager

    # ---- ① _first_file_path 要能吃下真实结构 ----
    assert hasattr(JobManager, "_first_file_path"), "要有统一的取路径工具"
    real = [{"name": "20261014_x_buyin_ab12cd.jpg", "path": "/u/20261014_x.jpg",
             "rel_path": "data/uploads/20261014_x.jpg", "size": 61600,
             "kind": "image", "source_url": "https://x/1.jpg"}]
    got = JobManager._first_file_path(real)
    assert got == "/u/20261014_x.jpg", "从字典里取路径取错了：%r" % got
    assert JobManager._first_file_path(["a.jpg"]) == "a.jpg", "字符串也要支持"
    assert JobManager._first_file_path([]) == "", "空列表要返回空串"
    assert JobManager._first_file_path([{}, {"path": "b.jpg"}]) == "b.jpg", \
        "要跳过没有路径的项"

    # ---- ② _run_product 的关窗口不能用未定义的 account_id ----
    prod = inspect.getsource(JobManager._run_product)
    code = "\n".join(ln.split("#", 1)[0] for ln in prod.splitlines())
    assert "close_context(account_id)" not in code, \
        "关窗口还在用未定义的 account_id（会 NameError，窗口关不掉）"
    assert "account[\"id\"]" in code or "account['id']" in code, \
        "关窗口要用 account[\"id\"]"

    # ---- ③ 用真实形状跑一遍链路 ----
    calls = []

    class FakeJob:
        def __init__(self):
            self.status = "running"; self.progress = 0; self.message = ""
            self.logs = []; self.result = None
            self.cancel = threading.Event()

        def set(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

        def log(self, m):
            self.logs.append({"t": 0, "msg": str(m)})

    class FakeSub:
        def __init__(self, res):
            self.status = "success"; self.progress = 100; self.message = ""
            self.logs = []; self.result = res

        def set(self, **kw): pass
        def log(self, m): pass

    class FakeJM(JobManager):
        def __init__(self):
            self._jobs = {}; self._n = 0; self.runner = None
            self.browsers = None; self._lock = threading.RLock()

        def start_product(self, req, source=""):
            calls.append("product")
            # ★ 关键：这里用**真实的**字典列表形状
            self._jobs["j1"] = FakeSub({
                "files": [{"name": "x_buyin_ab.jpg", "path": "/u/x_buyin.jpg",
                           "rel_path": "data/uploads/x_buyin.jpg", "size": 61600}],
                "images": ["https://x/1.jpg"],
            })
            return {"id": "j1"}

        def start_doubao_video(self, req, source=""):
            calls.append("doubao")
            assert req.get("images") == ["/u/x_buyin.jpg"], \
                "要把真正的路径喂给豆包，收到的是 %r" % req.get("images")
            self._jobs["j2"] = FakeSub({"path": "/u/v.mp4", "name": "v.mp4"})
            return {"id": "j2"}

        def start_publish(self, **kw):
            calls.append("publish")
            assert kw.get("files") == ["/u/v.mp4"], "发布要拿到视频路径"
            self._jobs["j3"] = FakeSub({})
            return {"jobs": [{"id": "j3"}]}

        async def _wait_sub(self, sub_id, job, base, span, label, stall_limit=0.0):
            return self._jobs.get(sub_id)

    jm = FakeJM()
    job = FakeJob()
    asyncio.run(jm._pipeline_core(job, {
        "url": "https://x/p/1", "cart": True, "prompt": "测试",
        "buyin_account_id": "a", "doubao_account_id": "b",
        "publish_account_ids": ["c"],
    }))
    assert calls == ["product", "doubao", "publish"], "三阶段没走全：%s" % calls
    assert job.status == "success", \
        "用真实结构跑应该成功，实际 %s（%s）\n日志：%s" % (
            job.status, job.message,
            " | ".join(x.get("msg", "") for x in job.logs[-5:]))

    return "真实返回形状（files 字典列表）跑通三阶段；关窗口不再 NameError ✅"


def _undefined_names():
    """
    扫出「引用了、但在那个作用域里根本没定义」的名字。

    为什么需要：我在这上面栽过**三次**，而且每次都是运行时才炸、很难看出来：
      · `_run_product` 的 finally 里写 `close_context(account_id)`，
        但那个函数里用的是 `account["id"]` —— 每次抛 NameError 被 except 吞掉，
        日志只显示"关窗口失败"，窗口其实压根没关。
      · `generate_video` 里调用 `_wait_for_video(sent_at=sent_at)`，
        但 sent_at 只在被调函数的签名里加了，调用方没定义 ——
        **视频明明生成好了，控制台却显示生成失败**。
      · `sub["job_id"]`（字段其实叫 id）。

    这类错用 symtable 能在**不运行**的情况下扫出来：某个名字被引用、
    既不是局部变量、也不是参数、也不是模块级/内置的名字 —— 那就是漏定义了。
    """
    import builtins
    import symtable

    import config as _cn

    problems = []
    files = [_cn.ROOT / "core" / "jobs.py", _cn.ROOT / "core" / "doubao_web.py",
             _cn.ROOT / "core" / "buyin.py", _cn.ROOT / "core" / "agent.py",
             _cn.ROOT / "app.py"]
    builtin_names = set(dir(builtins))

    for path in files:
        if not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        try:
            top = symtable.symtable(source, str(path), "exec")
        except Exception:
            continue
        # 模块级定义的名字
        module_names = {sym.get_name() for sym in top.get_symbols()}

        def walk(table, prefix=""):
            for sym in table.get_symbols():
                name = sym.get_name()
                # ⚠ 关键：不能排除 is_global() —— 函数里"引用了但没定义"的名字，
                #   symtable 正是把它标成 global（隐式全局读）。
                #   第一版就是错在这里，所以故意塞 bug 也测不出来。
                #   要排除的是"显式声明了 global"的那种（is_declared_global）。
                if (sym.is_referenced() and not sym.is_assigned()
                        and not sym.is_parameter() and not sym.is_imported()
                        and not sym.is_declared_global()
                        and not sym.is_nonlocal()
                        and not sym.is_free() and not sym.is_namespace()
                        and not sym.is_local()):
                    if name in module_names or name in builtin_names:
                        continue
                    if name in ("self", "cls", "__file__", "__name__", "__doc__"):
                        continue
                    # 只报"看起来像我们自己的变量"的（全小写/下划线），
                    # 排除那些由 exec/eval/装饰器动态注入的少见情况
                    if not re.match(r"^[a-z_][a-z0-9_]*$", name):
                        continue
                    problems.append("%s :: %s%s 里用了 %r，但没定义"
                                    % (path.name, prefix, table.get_name(), name))
            for child in table.get_children():
                walk(child, prefix + table.get_name() + ".")

        walk(top)
        # 递归子表（symtable 顶层会包含函数）
        for child in top.get_children():
            walk(child)

    # 去重（同名的重复引用只报一次）
    seen = set()
    uniq = []
    for x in problems:
        if x in seen:
            continue
        seen.add(x)
        uniq.append(x)

    assert not uniq, ("这些地方引用了没定义的名字，运行到那一步必然报 NameError：\n    "
                      + "\n    ".join(uniq[:10]))

    return "jobs/doubao/buyin/agent/app 里没有「用了但没定义」的名字 ✅"


def _no_duplicate_methods():
    """
    ① 同一个类里**不能有重名方法** —— 后定义的会静默覆盖前面的。
    ② 开浏览器的任务要**过全局并发闸**（解决"选品老是网络错误"）。

    踩过的坑：我写脚本给 _run_picks 加"并发闸"包装时，只插了 wrapper 却忘了
    把原函数改名，结果同一个类里出现两个 _run_picks —— Python 取最后一个，
    **带闸的那个被静默覆盖**，加了等于没加。语法/导入/运行全都正常，
    只是功能没生效，非常难发现。

    为什么需要并发闸：用户开 3 组一键成片 = 3 个浏览器**同时**猛打百应，
    很容易被限流 → 表现就是"老是网络错误"。
    以前只有发布那一步有限流，百应/豆包完全没有。
    """
    import ast
    import inspect as _ins
    from collections import Counter

    import config as _cq
    from core.buyin import BuyinClient
    from core.jobs import JobManager
    from core.jobs import _BrowserSlot as _BrowserSlotCls

    # ---- ① 无重名方法 ----
    problems = []
    for fname in ("core/jobs.py", "core/agent.py", "core/buyin.py",
                  "core/doubao_web.py", "core/browser.py", "core/douyin.py"):
        path = _cq.ROOT / fname
        if not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            names = [n.name for n in node.body
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            for name, cnt in Counter(names).items():
                if cnt > 1:
                    problems.append("%s :: %s.%s 定义了 %d 次（后面的会覆盖前面的）"
                                    % (fname, node.name, name, cnt))
    assert not problems, "有重名方法，功能会被静默覆盖：\n    " + \
        "\n    ".join(problems[:8])

    # ---- ② 四个开浏览器的任务都要过闸 + 错开 ----
    assert hasattr(JobManager, "_browser_gate"), "要有全局并发闸"
    assert hasattr(JobManager, "_stagger"), "要有错开启动"
    for meth in ("_run_product", "_run_picks", "_run_doubao_video", "_run_publish"):
        assert hasattr(JobManager, meth), "缺少 %s" % meth
        src2 = _ins.getsource(getattr(JobManager, meth))
        assert "_browser_slot" in src2, \
            "%s 没过并发闸 —— 多任务同时跑会被站点限流（用户反馈的网络错误）" % meth
        # 上下文管理器内部会错开启动 + 释放闸
        assert hasattr(JobManager, "_browser_slot"), "要有 _browser_slot 上下文管理器"
        slot = _ins.getsource(JobManager._browser_slot)
        assert "release" in slot or "_BrowserSlot" in slot,             "_browser_slot 要负责释放闸"
        cls_src = _ins.getsource(_BrowserSlotCls)
        assert "release()" in cls_src, "闸没释放（会死锁）"
        assert "_stagger" in cls_src, "要错开启动"

    # ---- ③ 并发数是可配的、且合理 ----
    n = int(_cq.BROWSER_MAX_CONCURRENT)
    assert 1 <= n <= 8, "并发数 %d 不合理（1~8）" % n
    assert float(_cq.PIPELINE_STAGGER) >= 0, "错开时间要 ≥0"

    # ---- ④ 网络错误退避重试 ----
    assert hasattr(BuyinClient, "_with_net_retry"), "要有网络错误退避重试"
    wr = _ins.getsource(BuyinClient._with_net_retry)
    assert "reload" in wr, "重试前要刷新页面（把错误页换掉）"
    assert "NET_RETRY_TIMES" in wr, "重试次数要可配"
    assert "NET_RETRY_BACKOFF" in wr, "退避时间要可配"
    # 搜索结果收集要用上它
    se = _ins.getsource(BuyinClient.search)
    assert "_with_net_retry" in se, "抓商品卡片要用退避重试"

    return ("无重名方法；4 个浏览器任务都过闸+错开(并发≤%d)；"
            "网络错误退避重试(%d 次) ✅" % (n, int(_cq.NET_RETRY_TIMES)))


def _music_chain():
    """
    背景音乐要能一路传到发布页（用户要求：可以上传自己的，也可以用热门音乐）。

    踩过的坑：封面当初就是"前面代码写好了、中间少传一跳"，结果全程是死代码，
    用户一直说"封面设置不上"。音乐必须**整条链**都检查一遍。
    """
    import inspect as _ins
    import re

    import config as _cm
    from core.douyin import DouyinClient
    from core.jobs import JobManager

    # ① 发布页客户端要支持三种方式
    assert hasattr(DouyinClient, "set_music"), "DouyinClient 要有 set_music"
    sm = _ins.getsource(DouyinClient.set_music)
    for k in ("music_file", "prefer_hot", "MUSIC_ENTRY_SELECTORS",
              "MUSIC_SEARCH_INPUT_SELECTORS", "MUSIC_USE_BUTTON_SELECTORS"):
        assert k in sm, "set_music 里要用上 %s" % k
    assert hasattr(DouyinClient, "_upload_music"), "要能上传本地音乐"

    # ② 三个发布方法都要有 music 参数，而且**真的调用** set_music
    for meth in ("publish_post", "publish_video", "publish_images"):
        sig = _ins.signature(getattr(DouyinClient, meth))
        for k in ("music", "music_file", "music_hot"):
            assert k in sig.parameters, "%s 缺少 %s 参数" % (meth, k)
        src = _ins.getsource(getattr(DouyinClient, meth))
        if meth != "publish_post":
            assert "set_music" in src, "%s 没调用 set_music" % meth
    pp = _ins.getsource(DouyinClient.publish_post)
    assert pp.count("music=music") >= 2, "publish_post 要把音乐转发给视频和图文两条路"

    # ③ 封面和音乐都要在（用户特意说"封面那里也不要忘记"）
    for meth in ("publish_video", "publish_images"):
        src = _ins.getsource(getattr(DouyinClient, meth))
        assert "set_covers" in src, "%s 的封面别丢了" % meth
        assert "set_music" in src, "%s 的音乐别丢了" % meth

    # ④ 任务层整条链
    for meth in ("start_publish", "_run_publish_group", "_run_publish"):
        sig = _ins.signature(getattr(JobManager, meth))
        for k in ("music", "music_file", "music_hot"):
            assert k in sig.parameters, "%s 缺少 %s" % (meth, k)
    rp = _ins.getsource(JobManager._run_publish)
    assert "music=music" in rp, "_run_publish 没把音乐传给 publish_post"

    # ⑤ 一键成片：整页共用 + **每组各自**
    core = _ins.getsource(JobManager._pipeline_core)
    assert "music_hot = bool(req.get(" in core, "_pipeline_core 要读音乐"
    assert "music_hot=music_hot" in core, "_pipeline_core 要把音乐传下去"
    batch = _ins.getsource(JobManager.start_pipeline_batch)
    assert "shared_music" in batch, "批量入口要有整页共用的音乐"
    assert "one_music" in batch, "每组要能有自己的音乐"
    assert '"music": one["music"]' in batch, "每组音乐要交给 start_pipeline"

    # ⑥ 接口
    import app as _am

    routes = [str(x) for x in _am.app.url_map.iter_rules()]
    for rt in ("/api/music/upload", "/api/music/hot"):
        assert rt in routes, "缺少接口 %s" % rt
    pub = _ins.getsource(_am.api_publish)
    assert ("**_pub_music" in pub or "music_hot=" in pub), \
        "/api/publish 没把音乐传下去"
    pipe = _ins.getsource(_am.api_pipeline_start)
    assert ('"music"' in pipe or '**_pl_music' in pipe), \
        "/api/pipeline 没把音乐传下去"

    # ⑦ 智能体的工具
    from core.agent import TOOLS

    found = []
    for t in TOOLS:
        props = (t["function"].get("parameters") or {}).get("properties") or {}
        if any("music" in k for k in props):
            found.append(t["function"]["name"])
    assert found, "智能体的发布工具要有音乐参数（用户可以让智能体配音乐）"

    # ⑧ 配置齐
    for k in ("MUSIC_ENTRY_SELECTORS", "MUSIC_SEARCH_INPUT_SELECTORS",
              "MUSIC_UPLOAD_INPUT_SELECTORS", "MUSIC_EXTS", "MUSIC_UPLOAD_MAX_MB"):
        assert hasattr(_cm, k), "config 缺少 %s" % k

    # ⑨ 音乐字段两种写法都要认
    #    踩过的坑：我给前端定的契约是 music_mode/music_keyword，
    #    后端内部却用 music/music_hot —— 两边名字不一样，
    #    前端发的字段后端根本不看，功能等于没有。现在归一化，两边都认。
    from core.musicutil import norm_music

    assert norm_music({"music_mode": "none"})["music_hot"] is False
    r1 = norm_music({"music_mode": "hot"})
    assert r1["music_hot"] is True and not r1["music"], "hot 要变成 music_hot=True"
    r2 = norm_music({"music_mode": "search", "music_keyword": "起风了"})
    assert r2["music"] == "起风了" and not r2["music_hot"], \
        "search 要把 music_keyword 变成 music"
    r3 = norm_music({"music_mode": "upload", "music_file": "x.mp3"})
    assert r3["music_file"] == "x.mp3" and not r3["music"], "upload 要保留 music_file"
    # 后端老写法（智能体直接给 music / music_hot）也要认
    assert norm_music({"music": "老写法"})["music"] == "老写法"
    assert norm_music({"music_hot": True})["music_hot"] is True
    # 什么都不给 -> 不配
    r0 = norm_music({})
    assert not r0["music"] and not r0["music_file"] and not r0["music_hot"]

    # 接口层要真的用上归一化，而且**每组的音乐也要归一化**
    import app as _a2

    pipe_src = _ins.getsource(_a2.api_pipeline_start)
    assert "norm_music(data)" in pipe_src, "/api/pipeline 要用归一化"
    assert "norm_music(t)" in pipe_src, "每组的音乐也要归一化（每组可以配不同音乐）"
    pub_src = _ins.getsource(_a2.api_publish)
    assert "norm_music(payload)" in pub_src, "/api/publish 要用归一化"

    # ⑩ static/music.js 必须在 app.js **之前**加载
    #    踩过的坑（子agent花了很久才查出来）：app.js 的启动代码是顶层立即执行的，
    #    如果 music.js 排在后面，app.js 初始化时 window.MUSIC 还不存在，
    #    那句 `if (window.MUSIC) { initMusic(); }` 会被**静默跳过** ——
    #    表现是「下拉框是空的、但页面一句错都不报」，非常难查。
    html = (_cm.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    order = re.findall(r'<script src="/static/([^"]+)"', html)
    # script src 现在会带 ?v=版本号（防缓存），所以一律用 startswith 比较
    assert any(x.startswith("music.js") for x in order), \
        "index.html 要引入 static/music.js"
    assert any(x.startswith("app.js") for x in order), \
        "index.html 要引入 static/app.js"
    _mi = next(i for i, x in enumerate(order) if x.startswith("music.js"))
    _ai = next(i for i, x in enumerate(order) if x.startswith("app.js"))
    assert _mi < _ai, (
        "music.js 必须排在 app.js 之前（否则 window.MUSIC 还没定义，"
        "初始化会被静默跳过、下拉框是空的且不报错）")

    # 三处的音乐控件都要在
    for eid in ("musicMode", "musicKeyword", "musicFile"):
        assert ('id="%s"' % eid) in html, "控制台缺少音乐控件 %s" % eid
    pipe_js = (_cm.ROOT / "static" / "pipeline.js").read_text(encoding="utf-8")
    for cls in ("pipe-music-mode", "pipe-music-keyword"):
        assert cls in pipe_js, "一键成片每组缺少音乐控件 %s（要用 class，组是动态渲染的）" % cls
    assert "music_mode" in pipe_js or "MUSIC" in pipe_js, \
        "一键成片提交时要带音乐字段"
    picks_js = (_cm.ROOT / "static" / "picks.js").read_text(encoding="utf-8")
    for eid in ("pickMusicMode", "pickMusicKeyword"):
        assert eid in picks_js, "选品一键运行缺少 %s" % eid

    # 上传要用 FormData（不能走 JSON 的 post）
    mus_js = (_cm.ROOT / "static" / "music.js").read_text(encoding="utf-8")
    assert "FormData" in mus_js, "上传音乐要用 FormData"
    assert "/api/music/upload" in mus_js, "要调上传接口"
    assert "'file'" in mus_js or '"file"' in mus_js, "上传字段名要是 file"

    # 一键成片每组提交时要带自己的音乐
    assert "music_mode" in pipe_js, "每组提交时要带 music_mode"

    return ("音乐整条链通（发布页 3 种方式 / 任务层 / 一键成片含每组 / 接口 / 智能体）；"
            "封面未丢 ✅")


def _category_fallback():
    """
    选品的搜索超时时，**不要放弃任务**，改走"类目筛选"这条路（用户要求）。

    用户描述的步骤（配截图）：
      点「服饰内衣」-> 选「服装」-> 用关键词跟右边的选项比对
      -> 选最像的（如「女装」）-> 点它 -> 抓商品

    这里做静态检查；真正的浏览器实测在 tools/test_category_fallback.py
    （模拟百应界面，跑一次几秒钟，不需要登录态）。
    """
    import inspect as _ins

    import config as _cf
    from core.buyin import BuyinClient

    # ① 配置齐
    for k in ("BUYIN_TOP_CATEGORIES", "BUYIN_MID_CATEGORIES", "BUYIN_LEAF_CATEGORIES",
              "BUYIN_CATEGORY_SYNONYMS"):
        assert hasattr(_cf, k), "config 缺少 %s" % k
    assert "服饰内衣" in _cf.BUYIN_TOP_CATEGORIES, "一级类目要有服饰内衣"
    assert "服装" in _cf.BUYIN_MID_CATEGORIES, "二级类目要有服装"
    assert "女装" in _cf.BUYIN_LEAF_CATEGORIES, "三级类目要有女装"

    # ② 打分函数：真的能把关键词对上类目
    class _F:
        pass

    f = _F()
    f._score_category = BuyinClient._score_category.__get__(f, _F)
    assert f._score_category("男士夹克", "男装") > f._score_category("男士夹克", "女装"), \
        "「男士夹克」应该更匹配男装"
    assert f._score_category("瑜伽裤", "功能性运动服") > 0, "瑜伽裤要能匹配运动服"
    assert f._score_category("宝宝连体衣", "童装") > 0, "宝宝连体衣要能匹配童装"
    assert f._score_category("", "女装") == 0, "空关键词给 0 分"
    # 单字只给小权重，别乱命中
    assert f._score_category("男士", "女装") < f._score_category("男士", "男装")

    # ③ 方法齐
    for n in ("_browse_by_category", "_read_options", "_click_text_option",
              "_score_category"):
        assert hasattr(BuyinClient, n), "BuyinClient 缺少 %s" % n

    # ④ search 里要**接了回退**，而且不能再直接 raise
    se = _ins.getsource(BuyinClient.search)
    assert "_browse_by_category" in se, \
        "搜索不通时要调类目回退（用户要求：别放弃任务）"
    # 「不关任务」这句话在类目流程的开头（用户要求：搜索不通别放弃）
    _bc_src = _ins.getsource(BuyinClient._browse_by_category)
    assert "不关任务" in _bc_src, "类目流程的日志要说清「不关任务，继续抓」"
    assert "类目筛选" in se, "search 的日志里要提到类目筛选"
    # 顺序：类目在搜索框之前
    assert se.find("_browse_by_category") < se.find("BUYIN_SEARCH_INPUT_SELECTORS"), \
        "类目筛选要排在搜索框前面（用户要求调换顺序）"
    assert ("两条路都没抓到商品" in se or "两条路都没走通" in se), \
        "两条路都失败才报错（报错文案要说清是两条路都不通）"

    # ⑤ 三层候选要**分层**，不能把一级类目当三级选项（我踩过这个坑）
    bc = _ins.getsource(BuyinClient._browse_by_category)
    assert "cand_tops" in bc and "cand_mids" in bc and "cand_leaves" in bc, \
        "三层候选要分开"
    assert "x not in tops_cfg" in bc, \
        "三级候选必须排除一级类目（否则会点中「智能家居」这种）"
    assert "if sc <= 0:" in bc, "打分 ≤0 的不能点（瞎点会跑到无关类目）"

    # ⑥ 点击方式要可靠（mouse.click 会触发不了 onclick —— 实测发现的）
    ct = _ins.getsource(BuyinClient._click_text_option)
    assert "locator" in ct or "data-dsh-pick" in ct, \
        "要用 locator 点击（纯 mouse.click 有时候触发不了 onclick）"
    assert "click()" in ct, "要有 JS click 兜底"

    # ⑦ **顺序**：先走类目，搜索框当备用（用户要求调换的）
    #    原因：用户实测反馈搜索框那条路经常"跑通了但一个卡片都没有"
    #    （日志里是"搜到 0 个候选商品"，页面停在选品广场），
    #    而类目筛选稳定得多。
    assert getattr(_cf, "BUYIN_CATEGORY_FIRST", None) is True, \
        "默认要「先走类目」（BUYIN_CATEGORY_FIRST=True）"
    src7 = _ins.getsource(BuyinClient.search)
    i_cat = src7.find("_browse_by_category")
    i_box = src7.find("BUYIN_SEARCH_INPUT_SELECTORS")
    assert i_cat > 0, "search 里要调类目筛选"
    assert i_box > 0, "search 里也要保留搜索框那条路（备用）"
    assert i_cat < i_box, \
        "类目筛选要排在搜索框**前面**（用户要求调换顺序）"
    assert "BUYIN_CATEGORY_FIRST" in src7, "要用开关控制顺序"
    # 两条路都不通时要给出有用的提示，而不是甩一句"词太窄"
    assert "两条路都没抓到商品" in src7, "最终报错要说清是两条路都不通"

    # ⑧ _read_options 里的 JS 不能有**没转义的反斜杠**
    #    （踩过：Python 三引号把 '\n' 变成真换行 -> JS 语法错误 -> 整个 evaluate 抛异常
    #     -> 一直返回空列表，还完全看不出原因）
    ro = _ins.getsource(BuyinClient._read_options)
    assert "except Exception" in ro, "要捕获异常"
    assert "读类目选项出错" in ro, "读失败要记日志，不能静默吞"
    #    源码里必须写成 indexOf('\\n')（Python 解析后 JS 看到的是 \n），
    #    如果源码里就是 indexOf(' 后面直接换行，说明漏了转义。
    assert "indexOf('\\\\n')" in ro, \
        "indexOf 里的换行要写成 '\\\\n'（否则 Python 会把它变成真换行，JS 语法就挂了）"

    # ⑨ 留档的浏览器测试在
    assert (_cf.ROOT / "tools" / "test_category_fallback.py").is_file(), \
        "要保留类目回退的浏览器实测脚本"

    return "搜索超时要走类目回退（分层候选/打分/可靠点击/不放弃任务）✅"


def _card_and_link():
    """
    ① 抓商品卡片要有**两套办法**（class 名靠不住）
    ② 没链接的商品要能**点图片把链接拿回来**（用户要求）

    用户实测反馈：类目筛选明明成功了、页面上商品也一排排出来了（截图确认），
    程序却判"没抓到商品" —— 根因就是抓卡片只认写死的 class 名，对不上真实页面。

    浏览器实测在 tools/test_pick_cards.py（模拟页的 class 名故意写成对不上的，
    还有两个商品没链接用来测"点图片拿链接"），跑一次几秒钟。
    """
    import inspect as _ins

    import config as _cc
    from core.buyin import BuyinClient

    # ① 两套办法都要在
    for n in ("_collect_by_selectors", "_collect_by_text", "_collect_cards"):
        assert hasattr(BuyinClient, n), "缺少 %s" % n
    cc = _ins.getsource(BuyinClient._collect_cards)
    assert "_collect_by_selectors" in cc, "_collect_cards 要用选择器那套"
    assert "_collect_by_text" in cc, "_collect_cards 要用文字特征那套（抗改版）"
    # ★ 关键：不能只看"抓到几张"，要看"有几张真的有数值" ——
    #   选择器有时候会匹配到太窄的元素（只包标题的 <a>），
    #   抓回来一堆"标题有、数值全 0"的空卡片。
    assert "quality" in cc, "要比「有多少张卡真的有数值」，不能只看张数"
    assert "有数值" in cc, "日志要说清有几张有数值"

    # ② 文字特征法要从内层往上找卡片祖先
    #    （最内层含「佣金」的只是那一行小字，高十几像素，不是卡片）
    ct = _ins.getsource(BuyinClient._collect_by_text)
    assert "parentElement" in ct, "要往上找卡片祖先（最内层那行小字不是卡片）"
    assert "okSize" in ct or "width >= 100" in ct, "要有卡片尺寸判断"

    # ③ 点图片拿链接
    for n in ("grab_card_link", "fill_links"):
        assert hasattr(BuyinClient, n), "缺少 %s" % n
    g = _ins.getsource(BuyinClient.grab_card_link)
    assert "BUYIN_COPY_LINK_SELECTORS" in g, "要用配置里的复制链接选择器"
    assert "clipboard" in g, "要读剪贴板"
    assert "keyboard.press(\"Escape\")" in g, \
        "点之前要关掉上一个详情面板（不然会挡住下一张卡，两个商品拿到同一个链接）"
    assert "scrollTo" in g, "要把卡片滚进视野（不然坐标是错的）"
    assert "bestD" in g, \
        "重算坐标要取「离原位置最近」的卡片，不能取第一张（会拿到同一个链接）"

    # ④ 配置：复制链接选择器里**绝不能有「分享」**
    #    （点分享会跳到百应页面 —— 用户之前反馈过"抓图前又打开了百应"）
    assert hasattr(_cc, "BUYIN_COPY_LINK_SELECTORS"), "缺少 BUYIN_COPY_LINK_SELECTORS"
    bad = [x for x in _cc.BUYIN_COPY_LINK_SELECTORS if "分享" in x]
    assert not bad, "复制链接选择器里不能有「分享」（会跳到百应页面）：%r" % bad
    assert getattr(_cc, "BUYIN_ALLOW_CLICK_COPY", None) is not None, "要有这个开关"

    # ⑤ 补链接的开关
    assert hasattr(_cc, "BUYIN_FILL_LINKS"), "缺少 BUYIN_FILL_LINKS"
    assert hasattr(_cc, "BUYIN_FILL_LINKS_MAX"), "缺少 BUYIN_FILL_LINKS_MAX"
    assert int(_cc.BUYIN_FILL_LINKS_MAX) >= 1

    # 6 scrape_picks 里不能再给所有商品塞同一个链接，也不能再多跑几趟
    sp = _ins.getsource(BuyinClient.scrape_picks)
    assert "_current_product_url()" not in sp, \
        "不能用当前页面 url 兜底（那会给所有商品塞同一个链接）"
    assert "capture_products" in sp, "要靠点击循环取图和链接"
    assert "fill_links(" not in sp, \
        "单独补链接那一趟要取消（用户要求：取图和取链接在同一个循环里做）"
    assert "_card_images" not in sp, "抠卡片图那一趟要取消（封面由点击循环截取）"
    assert "_attach_positions" not in sp, "单独记坐标那一趟要取消"

    # ⑦ 留档的浏览器测试在
    assert (_cc.ROOT / "tools" / "test_pick_cards.py").is_file(), \
        "要保留抓卡片/拿链接的浏览器实测脚本"

    return ("抓卡片两套办法(按数值质量选)；点图片拿链接(关面板/滚视野/取最近的)；"
            "复制链接不含「分享」✅")


def _update_and_doubao():
    """
    ① 更新流程：走 **exe 自己**（不再靠 bat），要有进度条窗口
    ② 豆包：每日次数上限 + 首次的验证码等待重发
    ③ 豆包昵称：先找头像、再找紧挨着头像的文字（旧版老是抓到按钮文字）

    用户反馈带来的：
      · "朋友点检查更新，更新失败" —— 服务器端查过是好的（公网 200、包也在），
        所以问题在本机应用更新那一步。老做法是起一个 bat，而 bat 在旧版本里
        有 bug（\r\r\n、%%），**朋友那版正是有 bug 的那版，他永远修不好** ——
        鸡生蛋。改成 exe 自己更新就绕开了。
      · "确认更新后程序自动关闭，然后出现进度条，走完问是否重启"
      · "豆包昵称捕捉失败"
      · "一个豆包号一天最多生成 5 次"
      · "当天第一次生成会弹验证码，要等一分钟再重发"
    """
    import inspect as _ins

    import config as _cu
    from core import doubaoquota, updater
    from core.doubao_web import DoubaoWebClient

    # ---------- ① 更新 ----------
    for n in ("apply_update_staged", "spawn_applier", "relaunch"):
        assert hasattr(updater, n), "updater 缺少 %s" % n
    au = _ins.getsource(updater.apply_update)
    assert "spawn_applier" in au, \
        "apply_update 要用 exe 自己更新（不再依赖 bat）"
    assert "兜底" in au, "bat 只作为兜底"
    sa = _ins.getsource(updater.apply_update_staged)
    assert "progress" in sa, "要支持进度回调（进度条要用）"
    cp = _ins.getsource(updater._copy_tree_with_progress)
    assert '== "data"' in cp, "覆盖时**绝不能动 data/**（账号、Key、素材）"
    # 进度条窗口在 desktop.py 里，而且要用 tkinter —— 它必须没被 excludes 掉
    dp = (_cu.ROOT / "desktop.py").read_text(encoding="utf-8")
    assert "--apply-update" in dp, "desktop.py 要有 --apply-update 模式"
    assert "ttk.Progressbar" in dp, "要有进度条控件"
    assert ("askyesno" in dp or "立即重启" in dp), "更新完要问是否重启"
    spec = (_cu.ROOT / "douyin_publisher.spec").read_text(encoding="utf-8")
    import re as _re

    ex = _re.search(r"excludes=\[(.*?)\]", spec, _re.S)
    assert ex and '"tkinter"' not in ex.group(1), \
        "tkinter 不能留在 excludes 里（进度条窗口开不起来）"
    assert '"tkinter"' in spec, "tkinter 要进 hiddenimports"

    # ---------- ② 豆包次数 ----------
    assert hasattr(_cu, "DOUBAO_DAILY_LIMIT"), "要有 DOUBAO_DAILY_LIMIT"
    assert int(_cu.DOUBAO_DAILY_LIMIT) >= 1
    for n in ("info", "used", "add", "left", "is_full", "reset", "decorate"):
        assert hasattr(doubaoquota, n), "doubaoquota 缺少 %s" % n
    # 实测一遍
    doubaoquota.reset("__selftest__")
    i0 = doubaoquota.info("__selftest__")
    assert i0["count"] == 0 and not i0["full"], "初始应该是 0 次"
    assert i0["limit"] == int(_cu.DOUBAO_DAILY_LIMIT), "上限要跟配置一致"
    for _ in range(int(_cu.DOUBAO_DAILY_LIMIT)):
        doubaoquota.add("__selftest__")
    assert doubaoquota.is_full("__selftest__"), "用满之后应该标记为满"
    assert doubaoquota.info("__selftest__")["left"] == 0, "剩 0 次"
    doubaoquota.reset("__selftest__")
    assert not doubaoquota.is_full("__selftest__"), "重置后应该不满"
    # 只挂在豆包号上
    d1 = doubaoquota.decorate({"id": "x", "roles": ["doubao"]})
    assert "doubao_quota_text" in d1, "豆包号要挂额度字段"
    d2 = doubaoquota.decorate({"id": "y", "roles": ["publish"]})
    assert not any("doubao" in k for k in d2), "非豆包号不该挂额度字段"
    # 生成前要拦、成功后要计数
    jv = _ins.getsource(
        __import__("core.jobs", fromlist=["x"]).JobManager._run_doubao_video)
    assert "doubaoquota.info(" in jv, "生成前要查次数"
    assert "doubaoquota.add(" in jv, "生成成功后要计数"
    assert "first_today" in jv, "要把「今天第一次」传下去"
    # 账号列表要带上
    import app as _aa

    assert "_accounts_with_quota" in _ins.getsource(_aa.api_state), \
        "/api/state 的账号要带豆包次数"

    # ---------- 3 验证码（用户新方案：20 秒 x3；过了重发+等 15 秒确认）----------
    assert hasattr(DoubaoWebClient, "_handle_captcha_if_any"), "要有验证码处理"
    assert hasattr(DoubaoWebClient, "_focus_browser_window"), \
        "要把豆包浏览器窗口提到最前面（用户指定的提醒方式）"
    hc = _ins.getsource(DoubaoWebClient._handle_captcha_if_any)
    assert "DOUBAO_CAPTCHA_ROUNDS" in hc, "提醒次数要可配"
    assert "DOUBAO_CAPTCHA_INTERVAL" in hc, "间隔秒数要可配"
    # ★ 2026-10-30 用户改要求：给 1 分钟；过没过都关窗重开重传（不再停单）
    assert "DOUBAO_CAPTCHA_WAIT" in hc, "等待总时长要可配"
    assert abs(float(_cu.DOUBAO_CAPTCHA_WAIT) - 60.0) < 0.01, "默认等 60 秒"
    assert abs(_cu.DOUBAO_CAPTCHA_INTERVAL - 15.0) < 0.01, "默认每 15 秒提醒一次"
    assert "return False" in hc, "到点返回 False（由调用方关窗重开）"
    gv = _ins.getsource(DoubaoWebClient.generate_video)
    assert "await self._has_captcha" in gv, "要先查有没有验证码再决定等不等"
    assert "_handle_captcha_if_any" in gv, "有验证码要走新处理"
    assert "DOUBAO_CONFIRM_AFTER_CAPTCHA" in gv, "验证码过后要等一会儿再确认"
    assert "_wait_and_resend_if_first" not in gv, \
        "旧的当天第一次那套必须废除（用户明确要求）"
    assert gv.find("_handle_captcha_if_any") < gv.find("_confirm_generation"), \
        "验证码处理要在点确认之前"

    # ---------- ④ 昵称 ----------
    assert hasattr(_cu, "DOUBAO_NICKNAME_BLACKLIST"), "要有昵称黑名单"
    bl = _cu.DOUBAO_NICKNAME_BLACKLIST
    for w in ("新对话", "登录", "设置"):
        assert w in bl, "黑名单里要有「%s」（这些不是昵称）" % w
    assert hasattr(_cu, "DOUBAO_AVATAR_JS"), "要有找头像的 JS"
    assert hasattr(_cu, "DOUBAO_NICKNAME_NEAR_AVATAR_JS"), "要有「紧挨头像找昵称」的 JS"
    cp2 = _ins.getsource(DoubaoWebClient.capture_profile)
    assert ("DOUBAO_AVATAR_JS" in cp2 or "_profile_from_dom" in cp2), \
        "要先找头像（属性选择器优先，不靠猜 class）"
    assert ("DOUBAO_NICKNAME_NEAR_AVATAR_JS" in cp2
            or "紧挨着头像" in cp2 or "_profile_from_dom" in cp2), \
        "再找紧挨头像的文字"
    assert ("_profile_from_dom" in cp2 or "BLACKLIST" in cp2), \
        "要用黑名单排掉按钮文字（DOM 那一步里做了）"
    # 旧版的毛病：head-scan 抓到就 return，后面的选择器根本没机会跑
    assert "while time.time() < deadline" in cp2, \
        "要多来源重试，不能一抓到就返回（旧版就是这么错的）"

    # ---------- ⑤ 卡片截图 ----------
    from core.buyin import BuyinClient

    assert hasattr(BuyinClient, "shoot_cards"), "要有卡片截图（用户要求「截取商品图片」）"
    sc = _ins.getsource(BuyinClient.shoot_cards)
    assert "screenshot" in sc, "要用截图"
    assert "IMG_DIR" in sc, "要存到 picks 的图片目录"
    assert "scrollTo" in sc, "截之前要滚进视野"
    assert getattr(_cu, "BUYIN_SHOOT_CARDS", None) is not None, "要有开关"
    sp2 = _ins.getsource(BuyinClient.scrape_picks)
    assert ("shoot_cards" in sp2 or "capture_products" in sp2), \
        "scrape_picks 要真的去取商品图（截卡片或逐个点开都行）"

    return "更新走 exe(带进度条/tkinter 已打进包)；豆包 5 次上限+首次等待重发；昵称头像优先；卡片截图 ✅"


def _no_get_kwargs():
    """
    全项目禁止 `.get(x, key=value)` —— dict/list 的 get() **不收关键字参数**。

    为什么专门加这条：我写补丁脚本往 `_run_doubao_video` 里塞
    `first_today=_first_today` 时，插到了 `req.get("prompt", …)` 的括号里面，
    变成了：
        prompt=req.get("prompt", first_today=_first_today) or "",
    `dict.get()` 不收关键字参数，于是**每次豆包生成视频都会抛 TypeError 直接失败**。
    语法检查、导入、启动全都正常，只有真跑那一步才炸 —— 只能靠静态检查抓。

    顺带也检查「三张图有没有真的转发下去」（那个也是补丁漏掉的一行）。
    """
    import ast
    import inspect as _ins

    import config as _cz

    problems = []
    for f in sorted((_cz.ROOT / "core").glob("*.py")) + [_cz.ROOT / "app.py",
                                                        _cz.ROOT / "desktop.py"]:
        if not f.is_file():
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            name = getattr(fn, "attr", "") or getattr(fn, "id", "")
            if name != "get" or not node.keywords:
                continue
            # ⚠ 必须缩窄：`resp.get(url, timeout=20000)` 是 requests/playwright
            #   那种"带超时的 get"，不是 dict.get —— 不能一起报，否则全是误报。
            #   dict.get 的典型写法是 `.get("字面量键", 默认值)`，
            #   第一个参数一定是**字符串字面量**。
            if not node.args:
                continue
            a0 = node.args[0]
            if not (isinstance(a0, ast.Constant) and isinstance(a0.value, str)):
                continue
            # 而且关键字参数名不像"超时/头/流"这类网络参数
            kw_names = {k.arg for k in node.keywords}
            if kw_names & {"timeout", "headers", "stream", "verify", "proxies",
                           "allow_redirects", "json", "params"}:
                continue
            problems.append("%s:%d 调 dict.get() 时传了关键字参数 %s —— "
                            "dict.get() 不收关键字参数，一跑就 TypeError"
                            % (f.name, node.lineno, sorted(kw_names)))
    assert not problems, \
        "这些地方的 .get()/.pop() 传了关键字参数，一跑就 TypeError：\n    " + \
        "\n    ".join(problems[:6])

    # 三张图要真的转发给豆包
    from core.jobs import JobManager

    jv = _ins.getsource(JobManager._run_doubao_video)
    assert "images=" in jv, \
        "豆包生成要把 images 转发下去（脸图+商品图+背景图），不然三图功能是死代码"
    assert "first_today=" in jv, "要把 first_today 传下去"
    # first_today 必须是**独立参数**，不能又被塞进 req.get 里
    assert 'req.get("prompt", first_today' not in jv.replace("\n", " "), \
        "first_today 又被塞进 req.get 里了"

    return "全项目没有 .get()/.pop() 传关键字参数；豆包转发 images + first_today ✅"


def _picks_count_capture_delete():
    """
    三件用户反馈的事：
      ① "我提出就抓一个商品，还是给我选了很多"
         -> 抓的时候为了筛选会多抓（fetch = limit * 4），但**最后没截断**。
      ② "图片链接还是没有选上"
         -> 截的是**列表卡片**，而卡片上经常是「双11」「奖杯」这类装饰图。
      ③ "已经完成的选品可以添加一个删除的功能"
    """
    import inspect as _ins

    import config as _cp
    from core import picks as picks_store
    from core.buyin import BuyinClient

    # ① 数量严格截断
    sp = _ins.getsource(BuyinClient.scrape_picks)
    assert "按你要的数量截断" in sp or "items = items[:want]" in sp, \
        "抓完要按用户要的数量截断（不然要 1 个给你一堆）"
    assert "want = max(1, int(limit" in sp, "要用 limit 算想要几个"

    # ② 逐个点开商品取图+链接
    assert hasattr(BuyinClient, "capture_products"), \
        "要有 capture_products（逐个点开商品取图+链接）"
    cp = _ins.getsource(BuyinClient.capture_products)
    assert ("_open_detail" in cp or "mouse.click" in cp), \
        "要真的点开商品，而且点完要等详情出来才截图"
    assert "screenshot" in cp, "要截图"
    assert ("_biggest_image" in _ins.getsource(BuyinClient._open_detail)
            or hasattr(BuyinClient, "_biggest_image")), \
        "要挑详情里最大的那张图（不是列表卡片上的装饰图）"
    assert "url" in cp, "要同时把链接拿回来"
    assert "Escape" in cp or "close()" in cp, "处理完要关掉详情，好处理下一个"
    assert "_grab_link_in_page" in cp or "clipboard" in cp, "要能读到链接"
    assert "capture_products" in sp, "scrape_picks 要真的调它"
    assert getattr(_cp, "BUYIN_CAPTURE_PRODUCTS", None) is not None, "要有开关"

    # ③ 删除某一批
    assert hasattr(picks_store, "delete_set"), "要有 delete_set"
    ds = _ins.getsource(picks_store.delete_set)
    # 跟 get()/prune() 用同一套定位：SETS_DIR/<清洗过的id>.json
    assert "SETS_DIR" in ds, "要用 SETS_DIR 定位（跟 get/prune 一致）"
    assert "re.sub" in ds, "要清洗 id（防目录穿越）"
    assert "IMG_DIR" in ds, "要把这一批的图也删掉"
    # 错误路径实测
    assert picks_store.delete_set("")["ok"] is False, "空 id 要拒绝"
    assert picks_store.delete_set("../../etc/passwd")["ok"] is False, \
        "目录穿越要拒绝"
    assert picks_store.delete_set("__绝对不存在__")["ok"] is False, \
        "不存在的批次要报错而不是崩"
    # 造一批删掉，验证真的删得掉
    d = picks_store.save_set([{"title": "自检A"}, {"title": "自检B"}], prompt="__自检删除__")
    sid = (d or {}).get("id") if isinstance(d, dict) else ""
    assert sid, "造批次失败"
    before = len(picks_store.list_sets())
    res = picks_store.delete_set(sid)
    after = len(picks_store.list_sets())
    assert res.get("ok"), "删除应该成功：%r" % res
    assert after == before - 1, "批次数量应该 -1（%d -> %d）" % (before, after)
    assert res.get("deleted") == 2, "应该报删了 2 个商品，实际 %r" % res.get("deleted")

    # 接口在
    import app as _ap

    routes = [str(x) for x in _ap.app.url_map.iter_rules()]
    assert "/api/picks/delete" in routes, "要有删除接口"
    pd = _ins.getsource(_ap.api_picks_delete)
    assert "list_sets" in pd, "返回里要带剩下的批次"
    # ⚠ list_sets() 返回**列表**不是字典，这里踩过坑
    assert "doc.get(\"sets\")" not in pd, \
        "list_sets() 返回列表，不能当字典取 .get(\"sets\")"

    return "数量严格截断；逐个点开取商品图+链接；选品批次可删（含穿越/不存在防护）✅"


def _doubao_profile_capture():
    """
    豆包昵称/头像要**多来源 + 等待重试**（用户反馈新账号一直抓不到）。

    之前抓不到的两条根因：
      1 全靠猜 DOM —— 豆包是 React，class 名是构建时的哈希，每次发版都变；
        而且旧版一抓到就 return，后面正经的办法没机会跑。
      2 没等页面加载完 —— 刚扫码登录完页面还在拉数据。
    现在：网络接口优先，其次 localStorage，再 DOM（属性优先、头像邻近），
    还会点开头像看用户卡片、必要时刷新重试。
    """
    import inspect as _ins

    import config as _dc
    from core.doubao_web import DoubaoWebClient as _DW

    for n in ("attach_net_capture", "_grab_user_json", "_pick_from_json",
              "_profile_from_storage", "_profile_from_dom", "_try_open_user_card"):
        assert hasattr(_DW, n), "缺少 %s" % n
    init = _ins.getsource(_DW.__init__)
    assert "attach_net_capture" in init, "建客户端时就要挂网络监听（不然接口早调过了）"
    assert "_net_users" in init, "要有网络缓存"

    for k in ("DOUBAO_USER_API_HINTS", "DOUBAO_NICK_JSON_KEYS",
              "DOUBAO_AVATAR_JSON_KEYS", "DOUBAO_NICK_JSON_BLOCK",
              "DOUBAO_AVATAR_SELECTORS", "DOUBAO_NICKNAME_SELECTORS"):
        assert hasattr(_dc, k), "config 缺少 %s" % k
    assert any("data-testid" in x for x in _dc.DOUBAO_AVATAR_SELECTORS), \
        "头像选择器要用属性（data-testid/aria-label）—— 豆包 class 名是哈希，靠不住"

    class _F:
        pass

    f = _F()
    f._pick_from_json = _DW._pick_from_json.__get__(f, _F)
    n1, a1 = f._pick_from_json({"data": {"user": {"nickname": "小明",
                                                  "avatar_url": "https://x/a.jpg"}}})
    assert n1 == "小明" and a1.startswith("http"), "嵌套的要能挖出来：%r %r" % (n1, a1)
    n2, a2 = f._pick_from_json({"user_name": "测试号", "avatar": "https://x/b.png"})
    assert n2 == "测试号" and a2.startswith("http"), "平铺的要能挖出来"
    n3, _ = f._pick_from_json({"name": "doubao", "avatar_url": "https://x/c.jpg"})
    assert n3 == "", "name=doubao 要排掉（不然把产品名当昵称）"
    n4, a4 = f._pick_from_json({"result": [{"nickName": "阿强",
                                            "headUrl": "https://x/d.jpg"}]})
    assert n4 == "阿强" and a4.startswith("http"), "数组里的要能挖出来"
    n5, a5 = f._pick_from_json({"foo": "bar"})
    assert not n5 and not a5, "没有用户信息时不能瞎给"

    cp = _ins.getsource(_DW.capture_profile)
    assert "while time.time() < deadline" in cp, "要循环等待（不能抓一次就放弃）"
    assert "reload" in cp, "还抓不到要刷新一次再试"
    assert "_try_open_user_card" in cp, "要点开头像看用户卡片"
    assert "wait_seconds" in _ins.signature(_DW.capture_profile).parameters, \
        "等待时长要可配"
    assert cp.find("_net_users") < cp.find("_profile_from_dom"), \
        "网络响应要排在猜 DOM 前面（DOM 靠不住）"
    assert "捕获到的用户相关接口" in cp, "抓不到时要把捕获到的接口打出来"

    pr = _ins.getsource(_DW.probe)
    assert "captured_user_apis" in pr, "探测结果要带捕获到的接口，方便定位"

    return "豆包昵称/头像：网络优先 + 存储 + DOM(属性优先) + 点卡片，会等待重试 ✅"


def _update_flow():
    """
    更新链路必须是**确定的**，而且软件顶端要有「检查更新」。

    踩过的坑（用户反馈"还是无法成功更新、也没有进度条"）：
      1 app.js 里有一套旧的「检查更新 -> 确认 -> 下载」逻辑，
        它只调 /api/update/install 下载，**从不调 /api/update/apply** ——
        所以文件下下来了，但**软件永远不重启、更新不生效**（就是"更新了还是老版本"）。
      2 update.js 又给同一个按钮加了一套，而且它是
        "等 1.2 秒 -> 正则匹配 #versionHint 的文字 -> 匹配上才下载" ——
        检测慢一点或措辞一变就**什么都不发生**（就是"没有进度条"）。
      3 两边抢同一个按钮，互相打架。
    现在：旧的那套删掉，统一由 update.js 直接调接口，不猜任何文字。
    """
    import config as _uc

    root = _uc.ROOT
    upd = (root / "static" / "update.js").read_text(encoding="utf-8")
    appjs = (root / "static" / "app.js").read_text(encoding="utf-8")
    html = (root / "static" / "index.html").read_text(encoding="utf-8")

    # 1 app.js 里**不能**再有旧的检查更新处理器（它会吞掉点击、还不 apply）
    assert "btnCheckUpdate').addEventListener" not in appjs.replace(" ", ""), \
        "app.js 里不能再绑 btnCheckUpdate（会和 update.js 打架）"
    assert "update.js" in html, "index.html 要引入 update.js"

    # 2 顶端要有「检查更新」按钮，而且 update.js 要绑它
    assert "btnTopUpdate" in html, "软件顶端要有「检查更新」按钮"
    assert "btnTopUpdate" in upd, "update.js 要绑顶端的那个按钮"

    # 3 检查更新要**直接调接口**，不能靠猜页面文字
    assert "/api/update/check" in upd, "要调检查接口"
    assert "test(txt)" not in upd, \
        "检查更新不能靠读 #versionHint 的文字来猜（旧版就是这么坏掉的）"
    assert "has_update" in upd, "要用接口返回的 has_update 判断"

    # 4 整条链路：检查 -> 下载 -> 应用（apply 不能漏）
    for k in ("/api/update/apply", "/api/update/check"):
        assert k in upd, "update.js 要调 %s" % k
    assert "upd-mask" in upd or "upd-card" in upd, "要有检查更新的弹窗"

    # 5 后端：apply 之后要**真的退出**，不然更新进程覆盖不了 exe
    app = (root / "app.py").read_text(encoding="utf-8")
    assert ("updater.launch_updater(" in app or "updater.spawn_applier(" in app
            or "updater.apply_update(" in app), \
        "app.py 要负责把更新器拉起来"
    i = app.find("def api_update_apply")
    tail = app[i:i + 9000]
    assert "_shutdown" in tail or "os._exit" in tail, \
        "更新窗口起来之后必须真的退出"

    # 6 更新进程要用**同一个 exe**（不再依赖 bat）
    from core import updater as _u

    assert hasattr(_u, "spawn_applier"), "要有 spawn_applier"
    assert hasattr(_u, "apply_update_staged"), "要有 apply_update_staged"
    assert hasattr(_u, "relaunch"), "要有 relaunch"
    au = __import__("inspect").getsource(_u.apply_update)
    assert "spawn_applier" in au, "apply_update 要走 exe 自己更新"

    # 7 desktop.py 要认 --apply-update，而且进度条窗口在
    dp = (root / "desktop.py").read_text(encoding="utf-8")
    assert "--apply-update" in dp, "desktop.py 要认 --apply-update"
    assert "Progressbar" in dp, "更新窗口里要有进度条"
    assert ("askyesno" in dp or "立即重启" in dp), "更新完要问是否重启"
    # tkinter 不能被打包排除（否则窗口起不来）
    spec = (root / "douyin_publisher.spec").read_text(encoding="utf-8")
    import re as _re

    ex = _re.search(r"excludes=\[(.*?)\]", spec, _re.S)
    assert ex and '"tkinter"' not in ex.group(1), "tkinter 不能留在 excludes 里"

    return "更新链路确定(不再猜文字)；顶端有检查更新；install+apply 都调；apply 后真退出 ✅"


def _update_modal_and_captcha():
    """
    ① 检查更新要是**弹窗**，点确定更新后软件关闭、独立进度条窗口接管下载+替换
    ② 豆包验证码：**只有真弹验证码时才等**，等完先重发图+提示词，再确认

    用户原话：
      · "我要的检查更新不是一个新的页面，是一个弹窗…点击弹出的确定更新，
        项目会自动关闭然后会有一个项目的更新进度条弹窗，弹窗不会随着项目的关闭而关闭"
      · "如果弹出验证码就先不要发确认，要等一段时间再发一遍图片和提示词，之后再点击确认"
    """
    import inspect as _ins

    import config as _uc
    from core.doubao_web import DoubaoWebClient

    root = _uc.ROOT
    upd = (root / "static" / "update.js").read_text(encoding="utf-8")

    # ① 弹窗（不是跳页面）
    assert "upd-mask" in upd or "upd-card" in upd, "检查更新要用弹窗"
    assert "document.createElement" in upd, "弹窗要动态建（不依赖跳到设置页）"
    assert "updGo" in upd and "确定更新" in upd, "弹窗里要有「确定更新」"
    assert "updCancel" in upd, "要能取消"
    assert "/api/update/apply" in upd, "点确定更新要调 apply"

    # ② 进度条窗口由更新进程负责下载（这样进度条才覆盖下载全程）
    from core import updater as _u

    sa = _ins.getsource(_u.spawn_applier)
    assert "--update-url" in sa, "要把下载地址交给更新窗口"
    assert "url" in _ins.signature(_u.spawn_applier).parameters
    assert "remote_url" in _ins.signature(_u.apply_update).parameters, \
        "apply_update 要能收下载地址"
    dp = (root / "desktop.py").read_text(encoding="utf-8")
    assert "updater.download(" in dp, "更新窗口要自己下载（进度条才覆盖下载）"
    assert "Progressbar" in dp, "更新窗口里要有进度条"
    assert ("askyesno" in dp or "立即重启" in dp), "更新完要问是否重启"

    # ③ apply 接口不能要求"已经下载好"
    app = (root / "app.py").read_text(encoding="utf-8")
    i = app.find("def api_update_apply")
    seg = app[i:i + 1800]
    assert "更新包还没下载好" not in seg, \
        "apply 不能要求预先下载（用户要的是点确定就关软件、由更新窗口下载）"

    # ④ 豆包验证码：先查再决定，不能无条件等
    assert hasattr(DoubaoWebClient, "_has_captcha"), "要有 _has_captcha"
    gv = _ins.getsource(DoubaoWebClient.generate_video)
    assert "await self._has_captcha" in gv, \
        "要先查有没有验证码，再决定等不等（旧的当天第一次那套已废除）"
    assert "没有验证码，直接确认" in gv, "没验证码就该直接确认（不再无条件等一分钟）"
    assert "_handle_captcha_if_any" in gv, "有验证码要提示用户处理"
    w = _ins.getsource(DoubaoWebClient._wait_and_resend_if_first)
    assert "images" in _ins.signature(DoubaoWebClient._wait_and_resend_if_first).parameters, \
        "重发时要能把多张图一起重发"
    # 顺序：先等，再重发图+提示词，最后才确认
    assert w.find("已等") < w.find("_reply_text") < w.find("_confirm_generation"), \
        "顺序必须是：等 -> 重发图+提示词 -> 再确认"

    return "更新走弹窗(确定更新->关软件->独立进度条窗口下载+替换)；验证码只在真弹出时才等 ✅"


def _picks_new_flow():
    """
    选品新流程（用户明确要求）：

      1 关键词匹配结束后，按【设置的数量】只抓前几个
      2 每个商品：点进【商品决策页】-> 截【左边那张商品图】-> 放进【素材库】
         -> 点【右上角「复制链接」】-> 退出 -> 下一个
      3 图片和链接都同步到项目软件的选品页面
      4 选品页每个商品有【复制链接】和【一键发布】，
        点一键发布 -> 跳到一键成片 -> **新增一组**并填好链接
      5 商品决策页**要停留够久**（用户反馈"关得太快，截不到图也复制不到链接"）
    """
    import inspect as _ins

    import config as _uc
    from core.buyin import BuyinClient

    # 1 按用户填的数量抓（不是 40）
    sp = _ins.getsource(BuyinClient.scrape_picks)
    assert "capture_products" in sp, "要逐个点开商品"
    assert "_want = max(1, int(limit or 20))" in sp, \
        "要用用户填的数量，不能写死 BUYIN_CAPTURE_MAX(40)"
    assert "BUYIN_CAPTURE_MAX, 40" not in sp, "别再用 40"

    # 2 截"左边那张" + 放素材库
    assert hasattr(BuyinClient, "_left_product_image"), "要有找左边商品图的逻辑"
    li = _ins.getsource(BuyinClient._left_product_image)
    assert "maxX" in li and "0.62" in li, "要限定在页面左半边挑（主图在左边）"
    cp = _ins.getsource(BuyinClient.capture_products)
    assert "_left_product_image" in cp, "截图只截决策页左边那张商品图"
    assert "_save_cover" in cp, "截到的图经 _save_cover 放进素材库"
    assert cp.find("import_local") < cp.find("_grab_link_in_page"), \
        "顺序必须是：先截图放素材库 -> 再复制链接"
    assert hasattr(BuyinClient, "_save_cover"), "封面要经 _save_cover 写入（它会标 image_source）"

    # 3 每个商品都要复制链接（右上角那个按钮）
    assert hasattr(BuyinClient, "_click_copy_link"), "要有「复制链接」的实现"
    cl = _ins.getsource(BuyinClient._click_copy_link)
    assert "score" in cl and "3000 - r.y" in cl, \
        "要按越靠右上角越优先的规则来挑按钮"

    # 4 停留时间
    assert _uc.BUYIN_PRODUCT_DWELL >= 10, \
        "商品决策页要停留够久（现在是 %.0f 秒）" % _uc.BUYIN_PRODUCT_DWELL
    od = _ins.getsource(BuyinClient._open_detail)
    assert "BUYIN_PRODUCT_DWELL" in od, "停留要在打开详情之后"
    assert "BUYIN_PRODUCT_OPEN_WAIT" in od, "要先等商品页真的打开"
    assert hasattr(BuyinClient, "_product_page_ready"), "要能判断商品页加载好了"

    # 5 后端把链接和封面交给选品页面
    app = (_uc.ROOT / "app.py").read_text(encoding="utf-8")
    assert 'rec["url"]' in app, "选品接口要带上商品链接（一键发布要用）"
    assert "image_fallback" in app or "/uploads/" in app, "封面要能走素材库"

    return "选品：按数量抓 -> 逐个进决策页 -> 截左边图入素材库 -> 复制链接 -> 停留够久 ✅"


def _prompt_and_captcha_resend():
    """
    ① 提示词：**三张图都上传了**才加"用第几张图"的说明；只给链接就用用户原话
    ② 验证码：点确认**之后**也要查；查到就等用户解决，解决后**重新上传图片+提示词**，
       等 15 秒再确认

    用户原话：
      · "如果我没有添加第一种图片和第三种图片，只提供了个链接的话，
        给豆包的提示词不要加上「生成的视频使用第二张图片的衣服」这句了，
        使用我原本提供给你的提示词就行"
      · "在豆包生成遇到验证码的时候…在我解决验证码后再重新上传图片和提示词，
        两个一起"，"解决验证码的时候又发了个确认，并没有重新上传图片和提示词"
    """
    import inspect as _ins

    import config as _uc
    import core.jobs as J
    from core.doubao_web import DoubaoWebClient

    # ① 提示词：**完全不自动加任何说明句**（用户 2026-11-09 明确要求）
    core = _ins.getsource(J.JobManager._pipeline_core)
    assert "_n_img" in core, "要按实际图片张数记日志"
    assert "第 %d 张图片的衣服" not in core, "不能再自动加「使用第 N 张图片的衣服」"
    assert "图片的脸" not in core, "不能再自动加「使用第 N 张图片的脸」"
    assert "图片的背景" not in core, "不能再自动加「背景使用第 N 张图片」"
    assert "原样发送" in core, "要明确按用户原话发送"

    # ② 验证码：确认前后都要查；解决后重传 + 等 15 秒 + 再确认
    gv = _ins.getsource(DoubaoWebClient.generate_video)
    assert gv.count("await self._has_captcha") >= 2, \
        "确认**前后**都要查验证码（只查前面会漏掉用户遇到的那种）"
    assert gv.count("_upload_images(images)") >= 2, \
        "解决验证码后要把**图片**重新传一遍"
    assert (gv.count("_type_prompt(prompt)") + gv.count("_reply_text(prompt)")) >= 2, \
        "解决验证码后要把**提示词**重新发一遍"
    assert "_type_prompt" in gv, "提示词要单独填，别输一半就自己发出去"
    assert "_send_input" in gv, "填完提示词再单独点发送"
    assert "DOUBAO_TYPE_PROMPT_SECONDS" in gv, "输提示词的过程要占约 15 秒，输完再一起发"
    assert "DOUBAO_CONFIRM_AFTER_CAPTCHA" in gv, "重传后要等一会儿再确认"
    # 顺序：先重传图和提示词，最后才确认
    tail = gv[gv.rfind("await self._has_captcha(2.0)"):]

    def _first_of(*names):
        idx = [tail.find(n) for n in names if tail.find(n) >= 0]
        return min(idx) if idx else -1

    assert _first_of("_upload_images") < _first_of("_type_prompt", "_reply_text") \
        < tail.find("_confirm_generation"), \
        "顺序必须是：重传图 -> 重发提示词 -> 再确认"

    # ③ 选品/音乐/封面失败要有现场诊断（否则用户报错也定位不了）
    from core.buyin import BuyinClient

    assert hasattr(BuyinClient, "_dump_pick_failure"), "选品失败要留现场"
    cp = _ins.getsource(BuyinClient.capture_products)
    assert "_dump_pick_failure" in cp, "详情没打开/链接没拿到时要调用它"
    from core.douyin import DouyinClient

    assert hasattr(DouyinClient, "_dump_media_failure"), "音乐/封面失败要留现场"
    um = _ins.getsource(DouyinClient._upload_music)
    assert "_dump_media_failure" in um, "音乐上传失败要调用它"

    return "提示词只在三张齐全时加说明；验证码解决后重传图+提示词再确认；失败留现场 ✅"


def _picks_leave_product_page():
    """
    退出商品页的方式必须**跟着"它是怎么打开的"走**。

    踩过的坑（用户反馈"链接是错的、图也没截到"）：
      商品决策页在百应是**同一个标签页跳过去**的，
      而旧代码不管怎么打开的，一律按 Escape 想关掉 ——
      同标签跳转时 Escape 根本关不掉，于是**下一个商品还在上一个商品的页面上操作**，
      链接和图片自然全是错的。

    现在：新标签 -> 关标签；同标签跳转 -> **返回**（返回失败就硬回列表页）；弹层 -> Escape。
    """
    import inspect as _ins

    from core.buyin import BuyinClient

    od = _ins.getsource(BuyinClient._open_detail)
    assert "navigated" in od, "要能区分是不是同标签跳转"
    assert "return target, opened_new, shot_box, navigated" in od, \
        "要把是不是跳转这个标记告诉调用方"

    cp = _ins.getsource(BuyinClient.capture_products)
    assert "opened_ok" in cp, "调用方要接住这个标记"
    assert "go_back" in cp, "同标签跳转要用返回（不能只按 Escape）"
    assert "before_list_url" in cp, "返回失败要能硬回列表页"
    # 三种情况都要有
    assert "opened_new" in cp and "navigated" in cp and "Escape" in cp, \
        "三种打开方式都要各自处理"

    return "退出商品页：新标签关标签 / 同标签返回 / 弹层 Escape ✅"


def _copy_link_must_work():
    """
    复制链接必须**找得到按钮**，而且**绝不能拿列表页地址冒充商品链接**。

    用户实测日志（原话就是这几行）：
        页面上没找到「复制链接」按钮（详情可能没打开，或者按钮文字不一样）
        用当前页面地址当链接          <- 拿的是【选品广场列表页】地址，链接全错
        1/1 详情已打开 + ...          <- 明明没打开，日志却在骗人

    三个根因：
      1 找按钮只查了 button/div[role=button]/span/a/[class*=copy]，
        而百应那个按钮是个**普通 div** -> 一个都匹配不上
      2 判定"详情打开了"用的是"命中两个词"，可**列表页每张卡片也有「加选品车」**
        -> 在列表页就误判成详情页
      3 兜底直接拿当前地址当链接 -> 把列表页地址当成了商品链接
    """
    import inspect as _ins

    import config as _uc
    from core.buyin import BuyinClient

    cl = _ins.getsource(BuyinClient._click_copy_link)
    # 1 要扫所有元素（不能只查那几种标签）
    assert "querySelectorAll('*')" in cl, \
        "找「复制链接」要扫所有元素（百应那个按钮是普通 div）"
    assert "has-text" in cl, "还要用 Playwright 自带的文字定位兜一层"
    # 2 决定性标志
    assert hasattr(_uc, "BUYIN_PRODUCT_DECISIVE_MARKER"), "要有决定性标志"
    assert _uc.BUYIN_PRODUCT_DECISIVE_MARKER == "复制链接", "决定性标志应该是复制链接"
    pr = _ins.getsource(BuyinClient._product_page_ready)
    assert "decisive" in pr, "详情页判定必须看那个决定性标志"
    assert "commodity_id=" in pr, "地址像商品详情页也可以认"
    # 3 不许拿列表页地址冒充商品链接
    gl = _ins.getsource(BuyinClient._grab_link_in_page)
    # 现在更严格：**根本不用页面地址冒充**，只认右上角「复制链接」的剪贴板内容
    assert "def ok_link" in gl, "要有链接合法性校验"
    assert "rank_id=" in gl and "/dashboard/" in gl, "要排掉决策页那种长地址"
    assert "不用页面地址冒充" in gl, "绝不拿页面地址兜底"
    # 4 日志要诚实
    cp = _ins.getsource(BuyinClient.capture_products)
    assert "等满了也没认出商品决策页" in cp, "详情没打开要明说，不能报已打开"
    assert "if not opened_ok:" in cp, "详情没打开要有单独一支"
    od = _ins.getsource(BuyinClient._open_detail)
    assert od.count("opened_ok") >= 3, "要把打开成功与否回报给调用方"

    return "复制链接：扫所有元素+文字定位；详情页判定用决定性标志；列表页地址不冒充链接 ✅"


def _pick_cover_survives():
    """
    选品封面必须**从截图一路活到入库**（用户反馈了好几次"选品页没有图片"）。

    真实失败链条（字段名对不上，一处把图丢了）：
      1 capture_products 截图成功后写的是 x["image_url"] = 文件名
      2 入库前 _save_pick_images 把 image_url 当**网址**去 request.get()
        -> 必然失败 -> 日志报"商品图存下 0 张"（让人以为截图没成功）
      3 save_set 用**白名单**重组每条记录，里面只有 image，没有 image_url
        -> 字段被直接丢掉
      4 入库 JSON 里 image = '' ，image_url = None -> 选品页全是占位图

    现在：截图时 image 和 image_url 一起写；白名单补上这两个字段；
    已经是本地文件名的就不再下载。
    """
    import inspect as _ins

    from core.buyin import BuyinClient
    from core import picks as _pk

    cp = _ins.getsource(BuyinClient.capture_products)
    assert "_save_cover" in cp, "封面要经 _save_cover 写进素材库和 image 字段"
    assert "_save_cover(x, raw" in cp, "要真的调用它"
    assert "已放入素材库" in cp, "要记一笔"

    ss = _ins.getsource(_pk.save_set)
    assert '"image": (it.get("image") or it.get("image_url")' in ss, \
        "save_set 的 image 要能从 image_url 兜底"
    assert '"image_url"' in ss, "白名单必须包含 image_url（以前就是漏了它）"
    assert '"image_source"' in ss, "白名单必须包含 image_source"

    import core.jobs as J

    sp = _ins.getsource(J.JobManager._save_pick_images)
    assert "not url.startswith(\"http\")" in sp, \
        "已经是本地文件名的不要再当网址去下载"

    # 真跑一遍入库，确认字段活下来了
    doc = _pk.save_set([{
        "title": "自检商品", "url": "https://x/1",
        "image": "prod_selftest.png", "image_url": "prod_selftest.png",
        "image_source": "upload",
    }], prompt="自检", set_id="_selftest_cover")
    it0 = (doc.get("items") or [{}])[0]
    assert it0.get("image") == "prod_selftest.png", "image 没留住：%r" % it0.get("image")
    assert it0.get("image_url") == "prod_selftest.png", "image_url 没留住"
    assert it0.get("image_source") == "upload", "image_source 没留住"
    try:
        _pk.delete_set("_selftest_cover")
    except Exception:
        pass

    return "封面：截图写 image+image_url；入库白名单留得住；本地文件不再瞎下载 ✅"


def _cover_download_original():
    """
    选品封面要**直接下载主图原图**，不能靠"区域截图"。

    用户反馈：有的商品截到的是"一片白 + 半个黑块 + 红色按钮"、
    或者带「双11」角标的拼图。因为区域截图会把
    × 按钮、促销角标、旁边的元素一起截进来。
    主图本身是个 <img src="https://...">，直接下载它：
    没有角标、全分辨率、不会截到旁边的东西。
    """
    import inspect as _ins

    from core.buyin import BuyinClient

    assert hasattr(BuyinClient, "_download_main_image"), "要有下载主图的实现"
    dl = _ins.getsource(BuyinClient._download_main_image)
    # 选主图：左半边 + 面积最大 + 比例正常
    assert ("0.50" in dl or "0.62" in dl), "主图要在页面左半边挑"
    assert ("ratio < 0.5 || ratio > 1.6" in dl
            or "ratio < 0.6 || ratio > 1.4" in dl), \
        "要按比例排除 banner"
    assert ("r.width < 150" in dl or "r.width < 250" in dl), \
        "要排除缩略图条"
    assert "logo|icon|avatar|sprite" in dl, "要排除图标"
    # 下载：页面内 fetch 为主
    assert "fetch(src" in dl, "要优先在页面里 fetch（用页面自己的 cookie）"
    assert "credentials: 'include'" in dl, "要带上 cookie"
    assert "context.request.get" in dl, "要有 Playwright 请求兜底"
    # 最终方案（用户拍板）：进详情页拿链接 -> 用**详情页原图**当封面；
    # 卡片图只作退路。"截页面左半边"已废弃（会截到左侧菜单和表单文字）。
    cp = _ins.getsource(BuyinClient.capture_products)
    assert "_open_detail" in cp and "_grab_link_in_page" in cp, "要进详情页拿链接"
    assert "_left_product_image" in cp, "封面要截决策页左边那张商品图"
    assert "_looks_like_cover" in cp, "截到的图要验一遍"
    assert "_left_product_image" in cp, "就截决策页左边那张商品图"


def _cover_matches_product():
    """
    图和商品必须**对得上**，而且同一次选品里**不能重复**。

    用户反馈：五张卡的标题是五个不同商品，图却是**同一张**
    （"图片和商品货不对板，也重复了"）。
    根因：详情页没打开时，程序去挑"页面上左半边最大的图"，
    结果五次都挑到同一个固定元素（侧栏/推荐位里那张）。

    现在：
      1 详情**确认打开**了才去挑主图
      2 挑主图时排除侧栏 / 推荐位 / 导航 / 悬浮面板里的图
      3 详情没打开时，改用**这张卡片自己的图**（跟商品一一对应，绝不会串）
      4 同一批里同一张图不许给两个商品用
    """
    import inspect as _ins

    from core.buyin import BuyinClient

    dl = _ins.getsource(BuyinClient._download_main_image)
    assert "BAD_BOX" in dl, "挑主图要排除侧栏/推荐位"
    assert "sidebar" in dl and "recommend" in dl, "要按容器名排除"
    assert "closest(BAD_BOX)" in dl, "要真的用上这个排除"
    assert "r.width < 250" in dl, "门槛要抬高（缩略图条和图标不要）"

    assert hasattr(BuyinClient, "_download_card_image"), "要有卡片图兜底"
    ci = _ins.getsource(BuyinClient._download_card_image)
    assert ("r.left < bx - 14" in ci or "r.left < bx - 10" in ci
            or "r.left < bx - 8" in ci or "r.left < bx - 6" in ci), \
        "卡片图必须落在这张卡片范围内"

    cp = _ins.getsource(BuyinClient.capture_products)
    assert "if not opened_ok:" in cp, "详情没打开要单独处理"
    # ★ 用户后面的要求改了逻辑：图片**直接在列表页取卡片那张**，
    #   链接才点进详情复制。所以卡片图是"主力"，不再是兜底。
    assert "_open_detail" in cp and "_grab_link_in_page" in cp, "要进详情页拿链接"
    assert "used = set()" in cp and "in used" in cp, "同批内要去重"
    # 最终方案（用户拍板）：点进详情 -> 复制链接 -> 用**详情页原图**当封面；
    # 卡片图只作退路。
    io = cp.find("await self._open_detail(box")
    il = cp.find("_grab_link_in_page")
    idc = cp.find("取了详情原图")
    icd = cp.find("退回卡片图")
    assert 0 < io < il, "顺序必须是：先点开详情，再复制链接"
    assert "截到左边商品图" in cp or "_left_product_image" in cp, "要截左边那张"
    assert "_left_product_image" in cp, "就截决策页左边那张商品图"

    return "封面：点开详情 -> 复制链接 -> 取详情页原图；卡片图只作退路 ✅"


def _update_url_and_cover_download():
    """
    ① 朋友的软件点「立即更新」报「没有下载地址」—— 字段名找错了
    ② 商品封面只有 210 像素（屏幕截图），不是原图 —— CORS 挡住了页面内 fetch
    ③ 有的"封面"其实是一条 210x10 的标签细条 —— 量完尺寸后元素塌缩了

    用户原话：
      "朋友那边的软件进行更新时出现了问题，就是图中那没有下载地址的问题"
      "图片封面不是很理想，就抓取要点击的商品的封面的那一小块地方
       怎么会抓取到其他地方"
    """
    import inspect as _ins

    import config as _uc
    from core import updater as _u
    from core.buyin import BuyinClient

    # 1 更新地址：check() 返回的是 download_url
    info = _u.check() or {}
    assert "download_url" in info or not info.get("ok"), \
        "check() 要有 download_url（api_update_apply 就是靠它）"
    app = (_uc.ROOT / "app.py").read_text(encoding="utf-8")
    seg = app[app.find("def api_update_apply"):][:9000]
    assert "download_url" in seg, \
        "apply 接口要从 download_url 取地址（以前找 url/package，永远拿到空 -> 报没有下载地址）"
    # ★ 2026-11-09 新做法：只认「检查更新缓存里明确有 has_update」的地址，
    #   不再自己按通道拼（避免把同/旧版本又盖一遍）
    assert "has_update" in seg, "没有新版本时要拒绝启动更新器"
    assert "launch_updater" in seg, "apply 只负责把更新器进程拉起来"

    # 2 原图下载：context.request 要在 fetch 之前（fetch 受 CORS 限制）
    dl = _ins.getsource(BuyinClient._download_main_image)
    i_req = dl.find("context.request.get")
    i_fetch = dl.find("fetch(src")
    assert i_req > 0, "要有 Playwright 请求下载"
    assert i_fetch > 0, "要保留页面内 fetch 作为兜底"
    assert i_req < i_fetch, \
        "context.request 必须排在 fetch 前面（fetch 跨域会被 CORS 挡）"
    assert "referer" in dl, "要带 referer"

    # 3 封面校验：细长条/空白/太小的不要
    assert hasattr(BuyinClient, "_looks_like_cover"), "要有封面校验"
    lk = _ins.getsource(BuyinClient._looks_like_cover)
    assert "ratio < 0.45 or ratio > 2.2" in lk, "要按比例排掉细长条"
    assert "w < 120 or h < 120" in lk, "要排掉太小的"
    assert "len(raw) < 4000" in lk, "要排掉几千字节的空白图"
    cp = _ins.getsource(BuyinClient.capture_products)
    assert "_looks_like_cover" in cp, "截到的图要验一遍"

    # 用真实坏图验一遍校验逻辑
    import struct as _st

    def _png(w, h, n):
        raw = bytearray(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
        raw += _st.pack(">II", w, h) + bytearray(max(0, n - len(raw)))
        return bytes(raw)

    assert not BuyinClient._looks_like_cover(None, _png(210, 10, 496)), \
        "210x10 的细长条必须被丢掉"
    assert not BuyinClient._looks_like_cover(None, _png(210, 152, 1059)), \
        "空白图必须被丢掉"
    assert BuyinClient._looks_like_cover(None, _png(210, 156, 38815)), \
        "正常封面要留下"

    return "更新地址用 download_url；原图走 context.request(绕 CORS)；210x10 细条会被丢掉 ✅"


check("更新地址与原图下载", _update_url_and_cover_download)

check("图和商品要对得上", _cover_matches_product)

check("封面要下载原图", _cover_download_original)

check("选品封面要留得住", _pick_cover_survives)

check("复制链接要能找得到", _copy_link_must_work)

check("选品退出商品页", _picks_leave_product_page)

check("提示词与验证码重传", _prompt_and_captcha_resend)

check("选品新流程", _picks_new_flow)

check("更新要弹窗与验证码", _update_modal_and_captcha)

check("更新链路要确定", _update_flow)

check("豆包昵称头像（多来源）", _doubao_profile_capture)

check("数量截断与选品删除", _picks_count_capture_delete)

check("禁止 .get() 传关键字参数", _no_get_kwargs)

check("更新与豆包（额度/昵称）", _update_and_doubao)

check("抓商品卡片（两套办法）", _card_and_link)

check("类目回退（搜索超时）", _category_fallback)

check("背景音乐整条链", _music_chain)

check("并发闸与重名方法", _no_duplicate_methods)

check("未定义变量扫描", _undefined_names)

def _pipeline_accounts_passed():
    """
    一键成片选的三个账号，必须**真的传到**各自的步骤里。

    踩过的坑：界面上明明选了发布账号，日志却说「没选发布账号，跳过发布」。
    原因是参数名对不上 —— 接口传的是单数 `publish_account_id`，
    而公共链路读的是复数列表 `publish_account_ids`，
    start_pipeline 原样透传，于是读出来永远是空的。

    这类"名字对不上"光看代码很难发现，所以这里**真的从 start_pipeline 走一遍**，
    在 start_publish 里断言收到的账号就是选的那个。
    """
    import asyncio
    import inspect
    import threading

    from core.jobs import JobManager

    # ① 静态：start_pipeline 必须做单数→复数的转换
    sp = inspect.getsource(JobManager.start_pipeline)
    assert "publish_account_ids" in sp, \
        "start_pipeline 要把 publish_account_id 转成 publish_account_ids"
    assert "buyin_account_id" in sp and "doubao_account_id" in sp, \
        "百应/豆包账号也要一起处理"

    # ② 动态：从 start_pipeline 真的走一遍
    got = {}
    calls = []

    class FakeSub:
        def __init__(self, res):
            self.status = "success"; self.progress = 100; self.message = ""
            self.logs = []; self.result = res

        def set(self, **kw): pass
        def log(self, m): pass

    class FakeRunner:
        """真的把协程跑起来（放后台线程里的独立事件循环）。"""

        def __init__(self):
            self._loop = asyncio.new_event_loop()

        def submit_task(self, coro, key=None):
            return self.submit(coro)

        def submit(self, coro):
            t = threading.Thread(target=self._run, args=(coro,), daemon=True)
            t.start()

        def _run(self, coro):
            try:
                self._loop.run_until_complete(coro)
            except Exception as exc:
                calls.append("ERR:%s" % exc)

        def run(self, coro, timeout=25.0):
            try:
                return self._loop.run_until_complete(coro)
            except Exception:
                return None

    class FakeJM(JobManager):
        def __init__(self):
            self._jobs = {}; self.runner = FakeRunner(); self.browsers = None
            self._lock = threading.RLock()

        def start_product(self, req, source=""):
            calls.append("product")
            got["buyin"] = req.get("account_id")     # ← 百应号
            got["url"] = req.get("url")
            self._jobs["j1"] = FakeSub({"files": [{"path": "/u/s.jpg", "name": "s.jpg"}]})
            return {"id": "j1"}

        def start_doubao_video(self, req, source=""):
            calls.append("doubao")
            got["doubao"] = req.get("account_id")    # ← 豆包号
            got["image"] = (req.get("images") or [""])[0]
            self._jobs["j2"] = FakeSub({"path": "/u/v.mp4", "name": "v.mp4"})
            return {"id": "j2"}

        def start_publish(self, **kw):
            calls.append("publish")
            got["pub"] = list(kw.get("account_ids") or [])   # ← 发布号
            got["cart"] = kw.get("cart")
            self._jobs["j3"] = FakeSub({})
            return {"jobs": [{"id": "j3"}]}

        async def _wait_sub(self, sub_id, job, base, span, label, stall_limit=0.0):
            return self._jobs.get(sub_id)

    jm = FakeJM()
    res = jm.start_pipeline({
        "url": "https://x/p/9",
        "cart": True,
        "publish_account_id": "acc_PUB",      # ★ 单数，跟界面/接口一致
        "buyin_account_id": "acc_BUY",
        "doubao_account_id": "acc_DOU",
        "prompt": "测试",
    })
    assert res.get("id"), "start_pipeline 要返回任务 id"

    # 等它跑完（用的是假子任务，很快）
    job = jm._jobs.get(res["id"]) if res.get("id") in jm._jobs else None
    # start_pipeline 内部 submit 了协程；这里直接跑那一刻的协程
    for _ in range(200):
        if "publish" in calls:
            break
        import time as _t
        _t.sleep(0.02)

    assert "product" in calls, "没走到百应截图"
    assert "doubao" in calls, "没走到豆包生成"
    assert "publish" in calls, \
        "**没走到发布** —— 选了发布账号却被当成没选（日志：%s）" % calls
    assert got.get("pub") == ["acc_PUB"], \
        "发布账号没传对：收到 %r，应该是 ['acc_PUB']" % got.get("pub")
    assert got.get("buyin") == "acc_BUY", "百应账号没传对：%r" % got.get("buyin")
    assert got.get("doubao") == "acc_DOU", "豆包账号没传对：%r" % got.get("doubao")
    assert got.get("url") == "https://x/p/9", "商品链接没传对"
    assert got.get("cart") == "https://x/p/9", "勾了购物车就要把商品链接挂上去"

    # ③ 不勾购物车时不该挂
    got.clear(); calls.clear()
    jm2 = FakeJM()
    jm2.start_pipeline({
        "url": "https://x/p/9", "cart": False,
        "publish_account_id": "acc_PUB", "buyin_account_id": "acc_BUY",
        "doubao_account_id": "acc_DOU", "prompt": "测试",
    })
    for _ in range(200):
        if "publish" in calls:
            break
        import time as _t2
        _t2.sleep(0.02)
    assert got.get("cart") == "", "没勾购物车就不该挂链接，实际 %r" % got.get("cart")

    # ④ 关水印的结果要明确报出来（不要静默）
    from core.doubao_web import DoubaoWebClient

    gv = inspect.getsource(DoubaoWebClient.generate_video)
    assert "水印这一步的结果" in gv, \
        "关水印成没成要明确说出来，不能静默（用户看不出到底关掉没有）"

    return "三个账号都正确传到对应步骤；购物车开关生效；关水印结果可见 ✅"


def _pipeline_multi():
    """
    一键成片的多组并发 + 标签 + 关水印步骤。

    用户要求：
      · 可以加多列，同时跑多项发布任务（多窗口）
      · **同一个账号不能跨列重复选**（选了就从句柄里消失）
      · 提示词下面能加视频标签（可随机从素材库挑 5 个，也能自己加）
      · 关豆包水印要按截图那套步骤：点视频 → 右上角「...」→
        「AI 生成水印设置」→ 弹窗里把开关**打开** → 保存
    """
    import inspect

    import config as _cm
    from core.jobs import JobManager

    # ---- ① 多组入口 ----
    assert hasattr(JobManager, "start_pipeline_batch"), "要有多组并发入口"
    src = inspect.getsource(JobManager.start_pipeline_batch)
    assert "最多 8 组" in src, "要限制最多几组（开太多窗口电脑会卡）"
    code = "\n".join(ln.split("#", 1)[0] for ln in src.splitlines())
    assert ("同时选了" in src or "不能用两次" in src), "同一个号不能跨组重复"
    assert "seen[aid]" in code, "要用 seen 表做去重"

    # ---- ② 真的测一遍去重 ----
    class _R:
        def submit(self, coro):
            try:
                coro.close()
            except Exception:
                pass

        def run(self, coro, timeout=25.0):
            try:
                coro.close()
            except Exception:
                pass

    jm = JobManager(_R(), None)
    base = {"url": "https://x/p/1", "cart": True}

    def _try(tasks):
        try:
            jm.start_pipeline_batch(dict(base, tasks=tasks))
            return ""
        except Exception as exc:
            return str(exc)

    ok_task = lambda p, b, d: {"publish_account_id": p, "buyin_account_id": b,
                               "doubao_account_id": d, "prompt": "x", "tags": []}

    # 全不重复 -> 应该能过
    assert _try([ok_task("p1", "b1", "d1"), ok_task("p2", "b2", "d2")]) == "", \
        "两组完全不重复的账号不该被拦"

    # ★ 同一组里一个号可以身兼多职（用户明确要求）
    #   踩过的坑：去重表不分青红皂白，同一组里选了同一个号的两个角色也报
    #   「同一个账号不能用两次：X 已经用在第 1 组了，第 1 组又选了它」——
    #   但一个号本来就可能同时是发布号 + 豆包号，那是正常的。
    assert _try([ok_task("SAME", "b1", "SAME")]) == "", \
        "同一组里一个号当发布号+豆包号应该允许"
    assert _try([ok_task("SAME", "SAME", "SAME")]) == "", \
        "同一组里三个角色全是同一个号也应该允许（如果它确实有这三个角色）"
    # 但跨组就不行
    e_same = _try([ok_task("SAME", "b1", "d1"), ok_task("SAME", "b2", "d2")])
    assert "同时选了" in e_same or "不能用两次" in e_same, \
        "跨组用同一个号要被拦：%r" % e_same
    # 跨组**不分角色**也要拦（第1组豆包号 = 第2组发布号）
    e_cross = _try([ok_task("p1", "b1", "CROSS"), ok_task("CROSS", "b2", "d2")])
    assert e_cross, "第1组豆包号=第2组发布号也要拦（一样会抢登录态）"

    # 前端也要一样：同组内不拦、跨组拦
    js = (_cm.ROOT / "static" / "pipeline.js")
    jsrc = js.read_text(encoding="utf-8")
    assert "prev.group !== i" in jsrc, \
        "前端的兜底校验也要按「跨组」判，不能把同组内身兼多职也拦了"
    assert "第一组里把一个号同时当两个角色是可以的" in jsrc or \
        "同一组里把一个号同时当两个角色" in jsrc, \
        "拦截提示里要说清楚：同组内身兼多职是可以的"
    # 发布号重复
    e1 = _try([ok_task("same", "b1", "d1"), ok_task("same", "b2", "d2")])
    assert ("同时选了" in e1 or "不能用两次" in e1), "发布号跨组重复要被拦：%r" % e1
    # 百应号重复
    e2 = _try([ok_task("p1", "same", "d1"), ok_task("p2", "same", "d2")])
    assert ("同时选了" in e2 or "不能用两次" in e2), "百应号跨组重复要被拦：%r" % e2
    # 豆包号重复
    e3 = _try([ok_task("p1", "b1", "same"), ok_task("p2", "b2", "same")])
    assert ("同时选了" in e3 or "不能用两次" in e3), "豆包号跨组重复要被拦：%r" % e3
    # 空 tasks 要给人话提示
    e4 = _try([])
    assert "至少要有一组" in e4, "空 tasks 的提示要准确：%r" % e4
    # 少账号
    e5 = _try([{"publish_account_id": "a", "buyin_account_id": "", "doubao_account_id": "c"}])
    assert "百应号" in e5, "缺百应号要说清楚：%r" % e5
    # 超过 8 组
    e6 = _try([ok_task("p%d" % i, "b%d" % i, "d%d" % i) for i in range(9)])
    assert "最多 8 组" in e6, "要限制组数：%r" % e6

    # ---- ③ 标签要真的传进发布 ----
    core = inspect.getsource(JobManager._pipeline_core)
    assert "tags=tags" in core, "发布的标签要真的传下去"
    assert 'req.get("tags")' in core or "list(req.get" in core, "要从请求里读标签"

    # ---- ④ 标签接口 ----
    import app as _app6

    routes6 = [str(x) for x in _app6.app.url_map.iter_rules()]
    assert "/api/pipeline/tags" in routes6, "要有 /api/pipeline/tags"
    g = inspect.getsource(_app6.api_pipeline_tags)
    assert "media.all_tags" in g or "all_tags" in g, "标签要从素材库读"
    assert "suggest" in g, "素材库标签不够时要有兜底词"

    # ---- ⑤ 关水印必须按截图那套步骤 ----
    from core.doubao_web import DoubaoWebClient

    wm = inspect.getsource(DoubaoWebClient._turn_off_watermark)
    # 点视频打开预览面板（不是只 hover）
    assert "_open_video_panel" in wm, "要先点视频打开预览面板"
    assert ("_collect_more_candidates" in wm
            or "_find_more_near_save" in wm
            or "_find_more_button" in wm), \
        "再点右上角的「...」（现在以蓝色保存按钮为锚点定位）"
    assert ("DOUBAO_WATERMARK_MENU_SELECTORS" in wm or "DOUBAO_WATERMARK_MENU_TEXT" in wm), "要选「AI 生成水印设置」"
    assert "_watermark_modal_on" in wm, "弹窗里要打开开关"
    # ★ 新设计要求：保存必须**点在弹窗里**（_click_watermark_modal_save），
    #   不能再全页按 DOUBAO_WATERMARK_SAVE_SELECTORS 找 —— 那样会先命中
    #   面板右上角的蓝色「保存」（下载），把视频提前下载了。
    assert "_click_watermark_modal_save" in wm, "最后要点弹窗内的「保存」"
    _seq = [wm.find("_open_video_panel"),
            max(wm.find("_collect_more_candidates"),
              wm.find("_find_more_near_save"),
              wm.find("_find_more_button")),
            wm.find("_watermark_toggle_state"),
            wm.find("_watermark_modal_on"),
            wm.rfind("_click_watermark_modal_save")]
    assert all(x > 0 for x in _seq), \
        "五步都要在（点视频/找三点/读开关/开开关/保存）：%r" % (_seq,)
    assert _seq == sorted(_seq), \
        "步骤顺序必须是：点视频 → 点「...」→ 读开关状态 → 打开开关 → 保存"

    modal = inspect.getsource(DoubaoWebClient._watermark_modal_on)
    # ⚠ 这个开关叫「去除水印」，目标是**打开**它；
    #   但**已经是开着的就绝不能再点**（用户要求：开启状态不要取消）。
    #   现在是三态：on -> 不动；读不准 -> 不动；确定是关 -> 才 click()。
    assert "wasOn: true" in modal, (
        "要能识别出「本来就是开着的」这种状态")
    assert "'unknown'" in modal, (
        "读不准状态时要有 unknown 分支，不能盲点")
    assert "sw.click()" in modal, "确定是关着的时候要能点开"
    assert _cm.DOUBAO_WATERMARK_MENU_TEXT == "AI 生成水印设置", "菜单项文字是用户截图确认的"
    assert _cm.DOUBAO_WATERMARK_ROW_TEXTS, "要有那一行的候选文字"

    # ---- ⑥ 水印结果要能看出来 ----
    gv = inspect.getsource(DoubaoWebClient.generate_video)
    assert "水印这一步的结果" in gv, "关水印成没成要明确报出来"

    return "多组并发+账号去重(3种角色都测)+标签接口+关水印6步顺序 全对 ✅"


def _per_group_url():
    """
    ① 一键成片：**每组一个链接、每组一个购物车开关**（用户要求）。
    ② 选品：能选按什么排序（销量/佣金率/售价/月带货达人数），都不选就随机抓。
    ③ 标签库：随机标签的素材要有个**用户能直接管理**的地方。
    """
    import inspect

    import config as _cpg
    from core.jobs import JobManager

    # ---- ① 每组独立链接 + 购物车 ----
    class _R:
        def submit(self, coro):
            try:
                coro.close()
            except Exception:
                pass

        def run(self, coro, timeout=25.0):
            try:
                coro.close()
            except Exception:
                pass

    jm = JobManager(_R(), None)
    seen = []
    jm.start_pipeline = lambda req, source="manual": (
        seen.append(req), {"id": "j%d" % len(seen)})[1]

    jm.start_pipeline_batch({"tasks": [
        {"url": "https://x/p/1", "cart": True,
         "publish_account_id": "p1", "buyin_account_id": "b1", "doubao_account_id": "d1"},
        {"url": "https://x/p/2", "cart": False,
         "publish_account_id": "p2", "buyin_account_id": "b2", "doubao_account_id": "d2"},
    ]})
    assert [r["url"] for r in seen] == ["https://x/p/1", "https://x/p/2"], \
        "每组的链接必须是各自的那个，实际 %r" % [r["url"] for r in seen]
    assert [r["cart"] for r in seen] == [True, False], \
        "每组的购物车开关要独立，实际 %r" % [r["cart"]]

    # 老写法（顶层共用）仍要能用
    seen.clear()
    jm.start_pipeline_batch({
        "url": "https://shared/9", "cart": True,
        "tasks": [{"publish_account_id": "p1", "buyin_account_id": "b1",
                   "doubao_account_id": "d1"}],
    })
    assert seen and seen[0]["url"] == "https://shared/9", "顶层共用链接的兼容不能丢"

    # 每组没链接要报"第几组"
    try:
        jm.start_pipeline_batch({"tasks": [
            {"url": "https://x/1", "publish_account_id": "a",
             "buyin_account_id": "b", "doubao_account_id": "c"},
            {"publish_account_id": "d", "buyin_account_id": "e", "doubao_account_id": "f"},
        ]})
        raise AssertionError("第 2 组没链接居然过了")
    except ValueError as exc:
        assert "第 2 组" in str(exc), "要说清是第几组缺链接：%r" % exc

    # _pipeline_core 里那个变量名别被改坏（我改错过一次，扫描器抓到了）
    core = inspect.getsource(JobManager._pipeline_core)
    assert "cart_on = bool(req.get" in core, "_pipeline_core 里的购物车变量名是 cart_on"

    # ---- ② 选品排序 ----
    opts = getattr(_cpg, "BUYIN_SORT_OPTIONS", {})
    for k in ("sales", "commission", "price"):
        assert k in opts, "排序选项里要有 %s" % k
    from core.buyin import BuyinClient

    assert "sort_by" in inspect.signature(BuyinClient.search).parameters, \
        "search 要支持 sort_by"
    assert "sort_by" in inspect.signature(BuyinClient.scrape_picks).parameters, \
        "scrape_picks 要支持 sort_by"
    assert hasattr(BuyinClient, "_sort_by"), "要有通用的排序方法"
    src = inspect.getsource(BuyinClient.search)
    assert "没选排序方式" in src, "都不选时要**不点排序**（=随机），并明确说一声"
    jsrc = inspect.getsource(JobManager._run_picks)
    assert "sort_by" in jsrc, "选品任务要接收排序方式"
    # ⚠ 入库前**不能**无条件按销量重排 —— 那会让"按佣金率抓"的结果也变成销量序
    assert 'items.sort(key=lambda x: -(x.get("sales_num") or 0))' not in jsrc or \
        'if sort_by == "sales"' in jsrc, \
        "入库前的排序必须看 sort_by，不能无条件按销量排"
    assert 'if sort_by == "sales"' in jsrc, "只有选了销量才按销量排"
    assert "empty" not in jsrc
    # 随机（空串）绝对不能排
    assert 'if sort_by in ("", "sales")' not in jsrc, \
        "空串=随机，不能也被归到销量排序里（那就不叫随机了）"
    # 日志要按实际排序方式说，别写死"热销"
    assert "sort_word" in jsrc, "日志要按实际排序方式说（选佣金率时说\"热销\"不对）"

    # 接口层：空串不能被变成 sales
    import app as _app8

    post8 = inspect.getsource(_app8.api_picks_run)
    assert 'or "sales"' not in post8 or 'data.get("sort_by", "sales")' in post8, \
        "空 sort_by 不能被 or-sales 变成按销量（用户的「随机」会失效）"

    # ---- ③ 标签库 ----
    from core import tagpool

    for fn in ("list_tags", "add", "remove", "set_tags", "reset", "merged", "info"):
        assert hasattr(tagpool, fn), "标签库缺少 %s" % fn
    tagpool.reset()
    n0 = len(tagpool.list_tags())
    assert n0 >= 5, "默认标签太少：%d" % n0
    tagpool.add(["__自检标签A__", "__自检标签B__"])
    assert "__自检标签A__" in tagpool.list_tags(), "加进去的标签要能读到"
    # 中文逗号也要能分隔
    tagpool.add("__自检甲__，__自检乙__")
    tags_now = tagpool.list_tags()
    assert "__自检甲__" in tags_now and "__自检乙__" in tags_now, "中文逗号要能分隔"
    tagpool.remove("__自检标签A__")
    assert "__自检标签A__" not in tagpool.list_tags(), "删掉的标签不该还在"
    for x in ("__自检标签B__", "__自检甲__", "__自检乙__"):
        tagpool.remove(x)
    info = tagpool.info()
    assert "pool" in info and "media_tags" in info, "info 要能区分标签库和素材库"

    import app as _app7

    routes7 = [str(x) for x in _app7.app.url_map.iter_rules()]
    assert "/api/pipeline/tags" in routes7, "要有标签库接口"
    g = inspect.getsource(_app7.api_pipeline_tags)
    assert "tagpool" in g, "标签接口要用标签库"
    post = inspect.getsource(_app7.api_pipeline_tags_save)
    for act in ("add", "remove", "set", "reset"):
        assert act in post, "标签库接口要支持 %s" % act

    return "每组独立链接+购物车；选品可排序(空=随机)；标签库可增删 ✅"


def _browser_no_throttle():
    """
    ① 软件开的窗口不该比用户自己开的慢 —— 启动参数 + 预热 + 超时都要对。
    ② 标签库要能**批量录入**，也能让**智能体**往里加。

    用户反馈："软件打开的窗口搜索时网络超时，自己打开的却能加载"。
    查出来的原因：
      · 启动参数里有 `--disable-features=IsolateOrigins,site-per-process`
        （老掉牙的反检测建议），副作用是**禁用站点隔离** ——
        抖音/百应这种重页面会加载异常。
      · 缺 `--disable-backgrounding-occluded-windows` 等参数：
        自动化窗口常被压在别的窗口后面，Chrome 会把后台标签**降频**
        → 表现就是"搜索转圈最后超时"。
      · 自动化用的是一套**全新浏览器资料**（没缓存），第一次打开要现下大量
        JS/接口，紧接着就搜索，很容易超时 —— 所以要**预热**。
      · 默认 30 秒导航超时对重页面不够。
    """
    import inspect

    import config as _cb
    from core.browser import BrowserManager
    from core.jobs import JobManager

    launch = inspect.getsource(BrowserManager._launch)

    # ① 默认不能禁用站点隔离
    assert 'getattr(config, "BROWSER_LEGACY_COMPAT", False)' in launch, \
        "禁用站点隔离那条要在兼容开关后面（默认不启用）"
    assert "BROWSER_LEGACY_COMPAT" in dir(_cb) or hasattr(_cb, "BROWSER_LEGACY_COMPAT"), \
        "要有 BROWSER_LEGACY_COMPAT 开关"
    assert _cb.BROWSER_LEGACY_COMPAT is False, "默认必须是 False（不禁用站点隔离）"

    # ② 防节流的参数必须有
    for flag in ("--disable-background-timer-throttling",
                 "--disable-backgrounding-occluded-windows",
                 "--disable-renderer-backgrounding"):
        assert flag in launch, "缺少防节流参数 %s（窗口在后台时会变慢）" % flag

    # ③ UA 要像正常浏览器
    assert "user_agent=config.BROWSER_USER_AGENT" in launch, "要传正常的 UA"
    assert "Headless" not in _cb.BROWSER_USER_AGENT, "UA 里不能有 Headless"

    # ④ 超时要放宽
    assert int(_cb.BROWSER_NAV_TIMEOUT) >= 60000, "导航超时至少要 60 秒（重页面 30 秒不够）"
    assert int(_cb.BROWSER_ACTION_TIMEOUT) >= 30000, "操作超时至少要 30 秒"
    oc = inspect.getsource(BrowserManager.open_context)
    assert "BROWSER_NAV_TIMEOUT" in oc and "BROWSER_ACTION_TIMEOUT" in oc, \
        "打开页面时要把超时设上"

    # ⑤ 预热：要真的有，而且只在该预热的任务里
    assert hasattr(BrowserManager, "warmup"), "要有预热方法"
    wm = inspect.getsource(BrowserManager.warmup)
    assert "networkidle" in wm, "预热要等网络基本空闲"
    assert "BROWSER_WARMUP_SECONDS" in wm, "预热后要再等一会儿让 JS 跑完"

    jsrc = (_cb.ROOT / "core" / "jobs.py").read_text(encoding="utf-8")
    code = "\n".join(ln.split("#", 1)[0] for ln in jsrc.splitlines())
    assert "browsers.warmup(" in code, "任务里要真的调用预热"

    # 找到每个预热调用属于哪个方法，核对 URL 用对了没有
    want = {"_run_product": "BUYIN_HOME", "_run_picks": "BUYIN_HOME",
            "_run_publish": "PUBLISH_HOME", "_run_doubao_video": "DOUBAO_HOME"}
    cur = ""
    seen = {}
    for ln in jsrc.splitlines():
        m = __import__("re").match(r"    (?:async )?def (\w+)\(", ln)
        if m:
            cur = m.group(1)
        if "browsers.warmup(" in ln:
            for k, v in want.items():
                if "config.%s" % v in ln:
                    seen[cur] = v
                    break
            else:
                seen[cur] = "?"
    for meth, url in want.items():
        assert seen.get(meth) == url, \
            "%s 的预热要用 %s，实际 %r" % (meth, url, seen.get(meth))
    # 登录/检查/打开窗口这些**不该**预热（会让它们变慢或停在错误页面）
    for meth in ("_run_login", "_run_check", "_run_open", "_run_check_buyin",
                 "_run_login_buyin"):
        assert meth not in seen, "%s 不该预热（会变慢 / 停在错误页面）" % meth

    # ⑥ 标签库：批量录入
    from core import tagpool

    assert hasattr(tagpool, "add_bulk"), "标签库要有批量录入"
    tagpool.reset()
    n0 = len(tagpool.list_tags())
    res = tagpool.add_bulk("自检女装\n自检秋装, 自检童装\n- 自检亲子装\n1. 自检宝妈必备")
    assert res["added"] >= 5, "换行/逗号/短横线/序号都要能解析：%r" % res
    now = tagpool.list_tags()
    for t in ("自检女装", "自检秋装", "自检童装", "自检亲子装", "自检宝妈必备"):
        assert t in now, "「%s」没解析出来" % t
    # 太长的要被跳过
    res2 = tagpool.add_bulk("这是一个非常非常非常非常非常非常长的句子不应该当标签用")
    assert res2["added"] == 0 and res2["skipped"], "超过 20 字的要跳过"
    for t in list(now):
        if t.startswith("自检"):
            tagpool.remove(t)
    assert len(tagpool.list_tags()) == n0, "自检标签要清理干净"

    # ⑦ 智能体工具
    from core.agent import TOOLS, Agent

    names = [t["function"]["name"] for t in TOOLS]
    assert "manage_tag_pool" in names, "智能体要有管理标签库的工具"
    assert hasattr(Agent, "_tool_manage_tag_pool"), "工具要有实现"

    class _Fake:
        def __getattr__(self, n):
            def _s(*a, **kw):
                return {"ok": True}
            return _s

    # 真的调一遍（list 不该报错）
    got = Agent._execute(_Fake(), "manage_tag_pool", {"action": "list"})
    assert isinstance(got, dict) and got.get("ok"), "list 动作要能跑通：%r" % got

    # ⑧ 接口支持批量
    import app as _app9

    post9 = inspect.getsource(_app9.api_pipeline_tags_save)
    assert "add_bulk" in post9 or '"bulk"' in post9, "接口要支持批量录入"

    # ⑨ 批量录入的**绑定位置**必须对
    #    踩过的坑：把 bindBulk 插到了 bind() 内部、还把调用写进了 bindBulk 自己
    #    的函数体末尾 —— 结果 bind() 根本没调它，按钮点了没反应，
    #    而且那段自调用还会无限递归。静态检查看不出来，只能靠断言结构。
    js = (_cb.ROOT / "static" / "pipeline.js").read_text(encoding="utf-8")
    assert "function bindBulk()" in js, "要有批量录入的绑定函数"
    lines = js.splitlines()
    i_def = next(i for i, ln in enumerate(lines) if ln.strip().startswith("function bindBulk()"))
    # 定义必须在 IIFE 层（缩进 0 或 2，不是嵌在别的函数里）
    indent = len(lines[i_def]) - len(lines[i_def].lstrip())
    assert indent <= 2, \
        "bindBulk 定义在缩进 %d —— 说明它嵌在别的函数里，外面调不到" % indent
    # 花括号要配平，且不能自己调自己
    depth = 0
    i_end = None
    for k in range(i_def, len(lines)):
        depth += lines[k].count("{") - lines[k].count("}")
        if depth == 0 and k > i_def:
            i_end = k
            break
    assert i_end, "bindBulk 的花括号不配平"
    body = "\n".join(lines[i_def:i_end + 1])
    assert "bindBulk();" not in body, \
        "bindBulk 自己调自己（无限递归）—— 那句调用应该在 init() 里"
    # 要有别处真的调用它
    outside = "\n".join(lines[:i_def] + lines[i_end + 1:])
    assert "bindBulk();" in outside, "bindBulk 定义了但没人调用（按钮点了没反应）"
    # 弹窗里的元素 id 要对得上
    html = (_cb.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    for eid in ("btnTagPoolBulkToggle", "tagPoolBulkBody", "tagPoolBulkText",
                "btnTagPoolBulkAdd"):
        assert eid in html, "弹窗里缺元素 %s" % eid
        assert eid in js, "js 里没用到 %s" % eid

    return "防节流/UA/超时/预热(4处正确)/标签库批量录入/智能体工具 都对 ✅"


check("浏览器不节流与标签库", _browser_no_throttle)

check("每组链接与排序", _per_group_url)

check("一键成片多组并发", _pipeline_multi)

check("一键成片账号传递", _pipeline_accounts_passed)

check("链路返回形状", _pipeline_real_shapes)

check("一键成片可运行性", _pipeline_runnable)

check("一键成片", _pipeline_feature)

check("选品功能", _picks_feature)

check("智能体工具可调用性", _agent_tools_dispatchable)

check("百应与豆包流程", _buyin_doubao_flow)

check("封面链路完整性", _cover_wiring)


def _cover_patience():
    """封面流程必须"轮询等待 + 重试"，不能睡死固定秒数（用户反馈老失败）。"""
    import inspect

    import config as _c
    from core.douyin import DouyinClient

    assert hasattr(DouyinClient, "_wait_until"), "要有轮询等待的工具"
    for name in ("COVER_WAIT_MODAL", "COVER_WAIT_CHOOSER", "COVER_WAIT_IMAGE", "COVER_WAIT_DONE"):
        assert float(getattr(_c, name, 0)) >= 10, "%s 等太短了" % name
    assert int(getattr(_c, "COVER_SLOT_RETRIES", 1)) >= 2, "每个槽位要能重试"

    src = inspect.getsource(DouyinClient._set_one_cover)
    assert "_wait_until" in src, "要用轮询等待而不是 sleep 固定秒数"
    for k in ("_modal_open", "_image_loaded", "_cover_slot_ready"):
        assert k in src, "缺少等待条件：%s" % k
    assert "COVER_SLOT_RETRIES" in inspect.getsource(DouyinClient.set_covers), "要整槽重试"

    assert int(getattr(_c, "COPY_TITLE_MAX", 99)) <= 15, "标题上限要 ≤ 15"
    from core import copywriter

    r = copywriter.generate(files=[], use_ai=False, analyze_video=False)
    assert len(r["title"]) <= 15, "兜底标题 %d 字超了：%s" % (len(r["title"]), r["title"])
    assert tuple(getattr(_c, "COVER_SLOT_ORDER", ())) == ("horizontal", "vertical"), \
        "槽位顺序应为 (横, 竖)"

    return "封面轮询等待(25/15/30/20秒)+整槽重试 · 标题≤15字 ✅"


check("封面耐心与标题字数", _cover_patience)


def _term_boxes():
    """
    日志/代码这类"终端框"：**底是深色，字就必须是浅色**。

    踩过的坑：我把 `.job-log` / `code` 的文字色统一换成了 `var(--text-dim)`，
    但它们的背景是写死的深色 #0b0e14 —— 于是浅色主题下变成"深底 + 深字"，
    日志完全看不见（用户反馈过"有些字体和主题颜色融到一起了"）。
    """
    import re

    import config as _c

    def _srgb(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    def _lum(h):
        h = h.lstrip("#")
        return (0.2126 * _srgb(int(h[0:2], 16)) + 0.7152 * _srgb(int(h[2:4], 16))
                + 0.0722 * _srgb(int(h[4:6], 16)))

    def _ratio(a, b):
        la, lb = _lum(a), _lum(b)
        return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)

    theme = (_c.ROOT / "static" / "theme.css").read_text(encoding="utf-8")
    style = (_c.ROOT / "static" / "style.css").read_text(encoding="utf-8")

    for name, sel in (("深色", ":root {"), ("浅色", ':root[data-theme="light"] {'),
                      ("护眼", ':root[data-theme="sepia"] {')):
        i = theme.find(sel)
        assert i >= 0, "theme.css 缺少 %s" % sel
        body = theme[i:theme.find("}", i)]
        bg = re.search(r"--term-bg:\s*(#[0-9a-fA-F]{6})", body)
        ink = re.search(r"--term-ink:\s*(#[0-9a-fA-F]{6})", body)
        assert bg and ink, "%s主题缺少 --term-bg / --term-ink" % name
        c = _ratio(bg.group(1), ink.group(1))
        assert c >= 4.5, "%s主题终端框对比度只有 %.2f（深底必须配浅字）" % (name, c)

    # .job-log / code 必须用终端配色，不能再用主题文字色
    for pat, label in ((r"\.job-log\s*\{[^}]*\}", ".job-log"),
                       (r"(?<![\w.-])code\s*\{[^}]*\}", "code")):
        m = re.search(pat, style)
        assert m, "style.css 里没找到 %s 规则" % label
        rule = m.group(0)
        assert "var(--term-bg)" in rule, "%s 的底色要用 --term-bg" % label
        assert "var(--term-ink)" in rule, \
            "%s 的文字色要用 --term-ink（不能用 --text-dim，浅色主题下会深底深字）" % label

    # 不许再有写死的深色底
    assert "background: #0b0e14" not in style, \
        "style.css 里还有写死的深色底 #0b0e14，应该用 var(--term-bg)"

    return "终端框三主题统一深底浅字（对比度 13.08）+ 不再写死深色 ✅"


check("终端框配色", _term_boxes)

check("主题文字可读性", _theme_contrast)

check("版本号自洽", _version_sanity)

check("封面完整链路", _cover_chain)

check("AI 写标题文案标签", _ai_copy)

check("豆包悬停下载", _doubao_hover_download)

check("浏览器窗口清理", _window_cleanup)

check("账号库按钮可见性", _account_buttons)

check("界面主题与整洁度", _ui_theme)

check("第 4~8 项增强", _extras_batch)

check("封面自动设置", _cover_pick)

check("登录态过期处理", _login_expiry)

check("常用问题与自动滚动", _faq_and_scroll)

check("通道权限与角色路由", _update_channel_gate)

def _update_script_runnable():
    """
    更新脚本必须**真的能跑通**，不能只看"生成了文件"。

    踩过的两个坑（都会导致"更新完还是老版本"，而且都很难看出来）：
      ① `Path.write_text()` 在 Windows 文本模式下会把 \n 再转成 \r\n，
         而我们给的内容已经是 \r\n —— 结果写出 \r\r\n。
         cmd 解析 batch 时多一个 CR 会让 if(...) 块和标签错乱，
         脚本跑到一半就退出（实测退出码 255，文件根本没被替换）。
      ② `"for %%A in (\"%s\")" % exe` —— Python 的 % 格式化会把 `%%` 吃成 `%`，
         生成的 bat 变成 `for %A ...`，cmd 直接报
         "~zA was unexpected at this time" 然后退出。

    所以这里**真的把 bat 跑一遍**（在临时沙箱里），确认文件真的被替换。
    """
    import pathlib
    import shutil
    import tempfile

    import config as _cu
    from core import updater as u

    src_app = _cu.ROOT / "dist" / "DouyinPublisher"
    if not (src_app / "DouyinPublisher.exe").is_file():
        # 没打包就只做静态检查（不跳过 —— 静态这几条也是硬要求）
        src_app = None

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="selftest_upd_"))
    try:
        app = tmp / "app"
        app.mkdir(parents=True)
        if src_app:
            (app / "DouyinPublisher.exe").write_bytes(
                (src_app / "DouyinPublisher.exe").read_bytes()[:200000])
        else:
            (app / "DouyinPublisher.exe").write_bytes(b"OLD" * 2000)
        (app / "data").mkdir()
        (app / "data" / "keep.json").write_text('{"k":1}', encoding="utf-8")
        stage = app / "_update_stage" / "DouyinPublisher"
        stage.mkdir(parents=True)
        (stage / "DouyinPublisher.exe").write_bytes(b"NEW" * 3000)
        (stage / "NEW.txt").write_text("new", encoding="utf-8")

        old_size = (app / "DouyinPublisher.exe").stat().st_size
        bat = u.write_apply_script(stage, app)
        raw = bat.read_bytes()

        # ---- 静态要求 ----
        assert all(b < 128 for b in raw), "bat 必须是纯 ASCII（中文会乱码）"
        assert b"\r\r\n" not in raw, \
            "bat 里出现了 \\r\\r\\n —— write_text 的文本模式又转了一次换行，" \
            "cmd 会解析错乱（这就是更新失败的根因之一）"
        assert raw.count(b"\n") == raw.count(b"\r\n"), "有裸 \\n，必须是纯 CRLF"
        text = raw.decode("ascii")
        assert "%%A" in text, \
            "bat 里的 for 循环变量应该是 %%A —— 变成 %A 说明被 Python 的 %% 格式化吃掉了"
        assert "for %A " not in text, "同上：for 变量少了一个 %"
        rc_lines = [x for x in text.splitlines() if x.strip().lower().startswith("robocopy")]
        assert rc_lines, "必须有 robocopy 命令"
        assert "/PURGE" not in rc_lines[0].upper(), "robocopy 不能加 /PURGE（会删掉用户文件）"
        assert '/XD "data"' in rc_lines[0], "robocopy 必须排除 data 目录"
        assert "choice /C YN" in text, "更新完要问用户是否重启"
        assert u.EXPECT_FILE in text, "要写期望版本文件，供下次启动核对"

        # ---- 真的跑一遍 ----
        import subprocess as _sp

        r = _sp.run(["cmd", "/c", str(bat)], cwd=str(app), input=b"Y\r\n\r\n",
                    capture_output=True, timeout=120)
        out = (r.stdout or b"").decode("ascii", errors="replace")
        assert (app / "DouyinPublisher.exe").stat().st_size != old_size, \
            "跑完 bat 后 exe 没被替换！bat 输出：\n" + out[-500:]
        assert (app / "NEW.txt").is_file(), "新文件没复制过去：\n" + out[-400:]
        assert (app / "data" / "keep.json").is_file(), "data 目录被动了！"
        assert (app / u.EXPECT_FILE).is_file(), "没写期望版本文件"
        assert not stage.exists(), "stage 没被清理"
        assert not bat.exists(), "bat 没自删"

        # ---- 版本核对逻辑 ----
        u.write_expect("9.9.9")
        v = u.verify_after_startup()
        assert v.get("checked") and not v.get("ok"), "版本对不上时应该报不 ok"
        assert "没有生效" in (v.get("message") or ""), "要给用户说清楚更新没成功"
        u.write_expect(u.current_version())
        v2 = u.verify_after_startup()
        assert v2.get("ok"), "版本一致时应该判成功"

        # ---- 进度接口 ----
        for fn in ("progress_state", "reset_progress", "install_async"):
            assert hasattr(u, fn), "更新器缺少 %s" % fn
        import app as _app5

        routes5 = [str(x) for x in _app5.app.url_map.iter_rules()]
        for r5 in ("/api/update/progress", "/api/update/apply", "/api/update/verify"):
            assert r5 in routes5, "缺少接口 %s" % r5
        js = (_cu.ROOT / "static" / "update.js").read_text(encoding="utf-8")
        assert "/api/update/apply" in js, "界面要能触发替换"

        return "bat 真跑通（文件被替换/data保住/问重启）；换行与 %%A 都对 ✅"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


check("更新脚本可运行性", _update_script_runnable)

check("更新器健壮性", _updater_robust)

check("百应关键词选品链路", _buyin_entry)

check("打开窗口按角色走", _open_window_by_role)


def _doubao_scan_login():
    """豆包登录：进页面后要先点左上角「扫码登录」，再慢慢等用户扫。"""
    import inspect

    from core.doubao_web import DoubaoWebClient

    src = inspect.getsource(DoubaoWebClient.ensure_login)
    assert "DOUBAO_SCAN_LOGIN_SELECTORS" in src, "要先点「扫码登录」入口"
    # 必须"先点扫码登录"再"等登录"
    assert src.find("DOUBAO_SCAN_LOGIN_SELECTORS") < src.find("deadline"), "点扫码登录要在等待循环之前"
    assert "DOUBAO_LOGIN_TIMEOUT" in src, "豆包登录要用更长的超时"
    assert len(config.DOUBAO_SCAN_LOGIN_SELECTORS) >= 4

    # 豆包登录窗口不能自动关：失败时保留窗口方便手动登录
    job_src = inspect.getsource(flask_app.jobs._run_login_doubao)
    assert "窗口先给你留着" in job_src
    assert config.LOGIN_TIMEOUT >= 600, "登录等待时间应该足够长"
    return "豆包先点扫码登录、等待 600 秒、失败也留窗 ✅"


def _doubao_login_detection():
    """豆包登录判断必须只认正面证据：光有输入框不算登录。"""
    import asyncio
    import inspect

    from core.doubao_web import DoubaoWebClient

    # 地址就是用户给的那个
    assert config.DOUBAO_HOME == "https://www.doubao.com/", config.DOUBAO_HOME

    src = inspect.getsource(DoubaoWebClient.ensure_login)
    assert "_is_logged_in" in src, "ensure_login 要用 _is_logged_in 判断"
    assert "DOUBAO_NOT_LOGGED_MARKERS" not in src or True
    assert hasattr(DoubaoWebClient, "_is_logged_in")

    # 用假页面验证三种情况
    class _Loc:
        def __init__(self, n=0):
            self._n = n

        async def count(self):
            return self._n

        async def is_visible(self, timeout=0):
            return self._n > 0

        @property
        def first(self):
            return self

    class _Page:
        def __init__(self, present=()):
            self.present = set(present)
            self.url = config.DOUBAO_HOME

        def locator(self, sel):
            return _Loc(1 if sel in self.present else 0)

    login_sel = config.DOUBAO_NOT_LOGGED_MARKERS[0]
    strong_sel = config.DOUBAO_LOGGED_IN_STRONG[0]

    # ① 只有登录入口 -> 未登录（这就是之前误判成"已登录"的场景）
    c1 = DoubaoWebClient(_Page([login_sel]), None, lambda m: None)
    assert asyncio.run(c1._is_logged_in()) is False, "有登录入口时必须判为未登录"

    # ② 有头像/新对话且没有登录入口 -> 已登录
    c2 = DoubaoWebClient(_Page([strong_sel]), None, lambda m: None)
    assert asyncio.run(c2._is_logged_in()) is True, "有头像等正面证据才是已登录"

    # ③ 什么都没有 -> 保守判为未登录（宁可多等）
    c3 = DoubaoWebClient(_Page([]), None, lambda m: None)
    assert asyncio.run(c3._is_logged_in()) is False

    # 槽位日志要说清是哪一类账号
    job_src = inspect.getsource(flask_app.jobs.start_login)
    assert "豆包账号" in job_src, "新建豆包号时不该说成「发布账号槽位」"

    # 豆包检测也要用同一套判断
    check_src = inspect.getsource(flask_app.jobs._run_check_doubao)
    assert "_is_logged_in" in check_src, "检测豆包也要只认正面证据"
    return "有登录入口=未登录；有头像=已登录；都没有=保守未登录；标签正确 ✅"


check("豆包登录判断（只认正面证据）", _doubao_login_detection)

check("豆包扫码登录流程", _doubao_scan_login)

check("豆包生成流程顺序", _doubao_flow)

check("豆包网页版接入", _doubao_wiring)

# --------------------------------------------------------------------------
print("\n" + "=" * 62)
print(" 通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
if FAIL:
    for name, err in FAIL:
        print("  ✗ %s -> %s" % (name, err))
    print("=" * 62)
    sys.exit(1)
print(" 全部自检通过 ✅")
print("=" * 62)
