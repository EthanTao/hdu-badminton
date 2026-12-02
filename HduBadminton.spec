# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：python -m PyInstaller HduBadminton.spec

产物：dist/HduBadminton.exe（单文件、无控制台窗口）
运行期的用户数据在 %APPDATA%\HduBadminton（config.yaml / state / logs），首次启动会从
打包内置的 config.example.yaml 复制一份。
"""
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

datas = [
    ("desktop/ui", "desktop/ui"),
    ("tools/refresh_token.py", "tools"),
    ("config.example.yaml", "."),
    ("api.example.yaml", "."),
]
binaries = []
hiddenimports = []

for pkg in ("webview", "pythonnet", "clr_loader"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# zoneinfo 在 Windows 上没有系统时区库：把当前解释器带的 share/zoneinfo 一起打包，
# app.py 启动时用 PYTHONTZPATH 指过去（见 desktop/app.py）。
import os as _os
import sys as _sys

_tz_src = _os.path.join(_sys.prefix, "share", "zoneinfo")
if _os.path.isdir(_tz_src):
    datas.append((_tz_src, "zoneinfo_data"))
else:  # 装了 tzdata 包的环境走这条
    datas += collect_data_files("tzdata")
    hiddenimports += ["tzdata"]

hiddenimports += collect_submodules("webview.platforms")
hiddenimports += ["clr", "pythonnet", "webview.platforms.winforms", "webview.platforms.edgechromium"]

a = Analysis(
    ["desktop/app.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas", "scipy", "IPython", "pytest", "PyQt5", "PyQt6", "PySide6"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="HduBadminton",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon="assets/app.ico",
)