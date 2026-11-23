# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['launch_tool.py'],
    pathex=[SPECPATH],
    binaries=[],
    datas=[('data', 'data')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={'matplotlib': {'backends': ['TkAgg', 'pdf']}},
    runtime_hooks=[],
    excludes=['pytest', 'torch', 'torchvision', 'transformers', 'tensorflow', 'cv2', 'pandas',
              'openpyxl', 'lxml', 'sqlalchemy', 'pyarrow', 'PyQt5', 'PyQt6', 'PySide2',
              'PySide6', 'shiboken2', 'shiboken6'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    # Supported external PKG: lazy imports no longer reopen the running EXE.
    # Always distribute the entire directory, including the adjacent .pkg.
    append_pkg=False,
    name='五色光源重建工具',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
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
    name='五色光源重建工具',
)
