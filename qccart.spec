# -*- coding: utf-8 -*-
"""PyInstaller spec：选品车助手"""
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve() if "SPECPATH" in globals() else Path.cwd()
if not (ROOT / "mini_cart").is_dir():
    ROOT = Path.cwd()

hidden = [
    "core.buyin", "core.buyin_cart", "core.pickcart", "core.doubao_web",
    "core.douyin_web", "core.publish", "core.browser", "core.store",
    "core.runner", "core.videoopt", "core.watermark", "core.jsonstore",
    "mini_cart.app", "mini_cart.worker", "mini_cart.bootstrap",
    "flask", "jinja2", "werkzeug", "playwright",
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
    [str(ROOT / "mini_cart" / "run.py")],
    pathex=[str(ROOT)],
    binaries=_binaries_extra,
    datas=[(str(ROOT / "mini_cart" / "static"), "mini_cart/static"),
           (str(ROOT / "mini_cart" / "seed"), "mini_cart/seed"),
           (str(ROOT / "mini_cart" / "bin"), "mini_cart/bin")],
    hiddenimports=list(hidden) + _hidden_extra,
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas", "scipy", "PyQt5", "PySide2"],
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="QCCart",
          debug=False, strip=False, upx=False, console=False, icon=None)
coll = COLLECT(exe, a.binaries, a.zipfiles, a.datas, strip=False, upx=False,
               name="QCCart")
