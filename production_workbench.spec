# -*- mode: python ; coding: utf-8 -*-
# Qt-only, onedir and external PKG: never distribute the executable alone.
a = Analysis(
    ['launch_production.py'], pathex=[SPECPATH], binaries=[],
    datas=[('data', 'data')], hiddenimports=[],
    hookspath=[], hooksconfig={'matplotlib': {'backends': ['QtAgg', 'pdf', 'Agg']}},
    runtime_hooks=[],
    excludes=['tkinter', '_tkinter', 'five_color_reconstruction_tool',
              'pytest', 'torch', 'torchvision', 'transformers', 'tensorflow', 'cv2',
              'pandas', 'openpyxl', 'lxml', 'sqlalchemy', 'pyarrow',
              'PyQt5', 'PyQt6', 'PySide2', 'shiboken2', 'PySide6.QtTest',
              'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtWebEngineCore',
              'PySide6.QtWebEngineWidgets', 'PySide6.QtMultimedia'],
    noarchive=False, optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, append_pkg=False,
    name='五色光源生产工作台', icon='data/production.ico', debug=False, bootloader_ignore_signals=False,
    strip=False, upx=False, console=False, disable_windowed_traceback=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='五色光源生产工作台')
