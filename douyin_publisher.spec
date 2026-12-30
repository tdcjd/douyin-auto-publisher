# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller 打包配置 —— 生成可分发的 Windows 桌面软件。

    .venv\\Scripts\\python.exe -m PyInstaller douyin_publisher.spec --noconfirm

产物：dist/DouyinPublisher/DouyinPublisher.exe（onedir，启动快）
分发：把整个 dist/DouyinPublisher 文件夹压成 zip 发给朋友，解压双击 exe 即可。
     用户的账号/素材数据会存在 exe 同级的 data/ 目录里，属于绿色便携软件。
"""

from PyInstaller.utils.hooks import collect_all

import pathlib

datas = []
binaries = []
hiddenimports = [
    "core.jsonstore",
    "core.template",
    "core.tts",
    "core.picksched",
    "core.picks",
    "core.report",
    "core.stats",
    "core.cover",
    "core.diag",
    "core.templates",
    "core.copywriter",
    "core.errors",
    # 第四种角色「抖音号」用的客户端（仿品功能）
    "core.douyin_web",
    "core.doubao_web",
    "core.buyin",
    "core.douyin",
    "core.targets",
    "core.review",
    # ★ 2026-11-17：工作台 + 精确选品（函数内延迟 import，显式列出来更保险）
    "core.workbench",
    "core.buyin_search",
    "core.qc_perm",
    "core.qcgroups",
    "core.tagpool",
    "core.library",
    "core.targetworks",
    "core.seeddata",
    "PIL",
    "PIL.Image",
    "PIL.ImageFilter",
    "PIL.ImageStat",
]

# Playwright 自带一个 node driver，必须整包带上
for pkg in ("playwright",):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# 前端静态资源
datas += [("static", "static")]
# ★ 2026-11-16：这两个是运行时要读的数据文件，必须打进包里：
#   core/doubao_guard.js      -> 「为你推荐」防误触脚本
#   core/apply_update.bat.tpl -> 批处理更新器模板
for _extra in ("doubao_guard.js", "apply_update.bat.tpl"):
    _f = pathlib.Path("core") / _extra
    if _f.is_file():
        datas += [(str(_f), "core")]
    else:
        print("  [spec] 警告：缺少 core/%s" % _extra)
# ★ 出厂自带的「作品简介文案库」「标签库」（朋友第一次运行会复制到 data）
try:
    from pathlib import Path as _P2
    _sd = _P2("seed")
    if _sd.is_dir():
        datas += [(str(_sd), "seed")]
except Exception:
    pass
# ★ 内置 ffmpeg：更新/清数据后依然能用（去水印/裁9:16/时长转换都要）
try:
    from pathlib import Path as _P
    _ff = _P("data/bin/ffmpeg.exe")
    if _ff.is_file():
        datas += [(str(_ff), "bin")]
except Exception:
    pass

hiddenimports += [
    # 更新进度条窗口要用 tkinter
    # ⚠ 它之前被写在 excludes 里，所以打包后没有 tkinter，
    #   进度条窗口一开就崩 —— 用户要求"确认更新后要有进度条"，
    #   不把这条移出来那个需求根本实现不了。
    "tkinter",
    "tkinter.ttk",
    "tkinter.messagebox",
    "tkinter.font",
    "tkinter.constants",
]


a = Analysis(
    ["desktop.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib", "pandas", "scipy",
        "PyQt5", "PySide2", "PySide6", "notebook", "IPython",
        "test", "unittest", "pydoc_data",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DouyinPublisher",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # 窗口程序：双击不弹黑框
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="DouyinPublisher",
)
