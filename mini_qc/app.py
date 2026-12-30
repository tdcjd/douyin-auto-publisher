# -*- coding: utf-8 -*-
"""小千川投放助手 —— Flask 后端（多账号 + 投放任务 + 自动更新）"""
from __future__ import annotations

import threading

from . import bootstrap

bootstrap.init()

from flask import Flask, jsonify, request, send_from_directory   # noqa: E402

import config                                                      # noqa: E402
from core import store                                             # noqa: E402
from core import updater                                           # noqa: E402
from . import worker                                               # noqa: E402

STATIC = bootstrap.MINI_ROOT / "static"


def create_app() -> Flask:
    app = Flask(__name__, static_folder=str(STATIC), static_url_path="/static")
    app.config["JSON_AS_ASCII"] = False

    # ---------------- 页面 ----------------
    @app.get("/")
    def index():
        return send_from_directory(str(STATIC), "index.html")

    # ---------------- 状态 ----------------
    @app.get("/api/state")
    def api_state():
        accs = [a for a in store.list_accounts()
                if "qianchuan" in (a.get("roles") or [])]
        out = []
        for a in accs:
            out.append({
                "id": a.get("id"),
                "name": a.get("display_name") or a.get("nickname") or a.get("id"),
                "avatar": a.get("avatar") or a.get("avatar_path") or "",
                "status": a.get("status") or "",
                "status_text": a.get("status_text") or "",
            })
        tasks = worker.list_tasks()[:12]
        running = sum(1 for t in tasks if t["status"] in ("queued", "running"))
        return jsonify({"ok": True, "accounts": out, "tasks": tasks,
                        "running": running,
                        "version": bootstrap.VERSION,
                        "app": bootstrap.APP_NAME})

    # ---------------- 账号 ----------------
    @app.post("/api/accounts/login")
    def api_login():
        """新建千川号并打开登录页扫码（进度写到任务日志里）。"""
        try:
            t = worker.start_login()
            return jsonify({"ok": True, "task": t,
                            "message": "正在打开巨量千川登录页，请看弹出的窗口扫码"})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)[:200]}), 400

    @app.post("/api/accounts/<aid>/check")
    def api_check(aid: str):
        try:
            ok, msg = worker.check_account(aid)
            return jsonify({"ok": ok, "message": msg})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)[:200]}), 400

    @app.delete("/api/accounts/<aid>")
    def api_del(aid: str):
        try:
            store.delete_account(aid)
            return jsonify({"ok": True, "message": "已删除"})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)[:200]}), 400

    # ---------------- 投放 ----------------
    @app.post("/api/run")
    def api_run():
        d = request.get_json(silent=True) or {}
        aid = (d.get("account_id") or "").strip()
        if not aid:
            return jsonify({"ok": False, "error": "没选千川号"}), 400
        try:
            works = int(d.get("works") or 1)
        except Exception:
            works = 1
        works = max(1, min(50, works))
        try:
            roi = float(d.get("roi") or config.QC_ROI_DEFAULT)
            budget = float(d.get("budget") or config.QC_BUDGET_DEFAULT)
        except Exception:
            roi, budget = config.QC_ROI_DEFAULT, config.QC_BUDGET_DEFAULT
        t = worker.start(aid, roi, budget, works)
        return jsonify({"ok": True, "task": t,
                        "message": "已开始投放 %d 个作品" % works})

    @app.post("/api/stop")
    def api_stop():
        n = worker.stop_all()
        return jsonify({"ok": True, "stops": n, "message": "已发送停止指令"})

    # ---------------- 更新 ----------------
    @app.get("/api/update/check")
    def api_update_check():
        try:
            d = updater.check(channel="stable")
            d["local"] = bootstrap.VERSION
            return jsonify(d)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)[:160]}), 400

    return app
