# -*- coding: utf-8 -*-
"""
小千川投放助手（独立小软件）—— 启动引导。

⚠ 必须在 import core.* 之前调用 patch_paths()，
  这样浏览器 profile、账号库都落在 mini_qc/data 下，
  和主项目的数据完全隔离（朋友用不会碰到你的账号）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

MINI_ROOT = Path(__file__).resolve().parent          # …/mini_qc
PROJECT_ROOT = MINI_ROOT.parent                       # 主项目根（复用 core/*）
MINI_DATA = MINI_ROOT / "data"

VERSION = "1.0.5"
APP_NAME = "小千川投放助手"


def ensure_on_path() -> None:
    """让 mini 能 import 到主项目的 core / config。"""
    for p in (str(PROJECT_ROOT),):
        if p not in sys.path:
            sys.path.insert(0, p)


def patch_paths() -> None:
    """把数据目录指到 mini 自己这边（必须在 import core 之前）。"""
    ensure_on_path()
    import config  # noqa: E402

    MINI_DATA.mkdir(parents=True, exist_ok=True)
    config.DATA_DIR = MINI_DATA
    config.PROFILE_DIR = MINI_DATA / "profiles"
    config.UPLOAD_DIR = MINI_DATA / "uploads"
    config.BIN_DIR = MINI_DATA / "bin"
    # ★ 账号库/设置文件也必须指过来，否则会读到主项目的账号
    if hasattr(config, "ACCOUNTS_FILE"):
        config.ACCOUNTS_FILE = MINI_DATA / "accounts.json"
    if hasattr(config, "SETTINGS_FILE"):
        config.SETTINGS_FILE = MINI_DATA / "settings.json"
    config.LOG_DIR = MINI_DATA / "logs"
    for d in (config.PROFILE_DIR, config.UPLOAD_DIR, config.BIN_DIR,
              MINI_DATA / "logs"):
        try:
            Path(d).mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

    # 独立更新通道：同一个 8090 端口下的子目录，不用开新端口
    config.UPDATE_SERVERS = {
        "stable": os.getenv("QCMINI_UPDATE_STABLE",
                            "http://example.invalid:8090/qcmini"),
        "test": os.getenv("QCMINI_UPDATE_TEST",
                          "http://example.invalid:8091/qcmini-test"),
    }
    config.UPDATE_CHANNEL = "stable"
    # 小软件只做投放，不需要这些重活
    config.HEADLESS = bool(os.getenv("QCMINI_HEADLESS", ""))


def init() -> None:
    patch_paths()
