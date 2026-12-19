# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller：把 backend/main.py 打成独立后端 exe，供打包版 Electron 调用。

打包命令（在仓库根执行）：
    py -m PyInstaller --noconfirm --clean backend/qqtool-backend.spec
产物：dist/backend/qqtool-backend.exe
"""
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
BACKEND = ROOT / "backend"

a = Analysis(
    [str(BACKEND / "main.py")],
    pathex=[str(BACKEND), str(BACKEND / "media")],
    binaries=[],
    datas=[],
    hiddenimports=[
        "decrypt",
        "tagging",
        "store",
        "normalize_tags",
        "fill_media",
        "sync_tags",
        "mutagen",
        "requests",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pydoc", "doctest", "test"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="qqtool-backend",
    debug=False,
    strip=False,
    upx=False,
    console=True,
)
