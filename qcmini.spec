# -*- coding: utf-8 -*-
"""PyInstaller spec：小千川投放助手（mini_qc）

产物：dist/QCMini/QCMini.exe（onedir）
包含：mini_qc/*（含 static）、主项目的 core/*.py、config.py
不包含：主项目的 data/（mini 自己会建 mini_qc/data）
"""
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve() if "SPECPATH" in globals() else Path.cwd()
if not (ROOT / "mini_qc").is_dir():
    ROOT = Path.cwd()

block_cipher = None

datas = [
    (str(ROOT / "mini_qc" / "static"), "mini_qc/static"),
]

hidden = [
    "core.qianchuan", "core.browser", "core.store", "core.runner",
    "core.jsonstore", "core.updater", "core.winwin", "core.media",
    "core.watermark", "core.videoopt", "core.qctask", "core.qc_big",
    "core.qc_record", "core.oceanengine", "mini_qc.app", "mini_qc.worker",
    "mini_qc.accounts", "flask", "jinja2", "werkzeug", "playwright",
]

# ★ 把 Playwright 的 node driver 整包打进来（别人电脑上才是真的能开浏览器）
from PyInstaller.utils.hooks import collect_all as _collect_all

_binaries_extra = []
_hidden_extra = []
for _pkg in ("playwright", "greenlet", "pyee"):
    try:
        _d, _b, _h = _collect_all(_pkg)
        datas += _d
        _binaries_extra += _b
        _hidden_extra += _h
    except Exception:
        pass

a = Analysis(
    [str(ROOT / "mini_qc" / "run.py")],
    pathex=[str(ROOT)],
    binaries=_binaries_extra,
    datas=datas,
    hiddenimports=list(hidden) + _hidden_extra,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas", "scipy",
              "PyQt5", "PySide2", "IPython", "pytest"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="QCMini",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="QCMini",
)
