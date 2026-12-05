# -*- mode: python ; coding: utf-8 -*-
# PyInstaller build for fxapK - single windowed exe, stdlib only.
a = Analysis(
    ['fxapk.py'],
    pathex=[],
    binaries=[],
    datas=[('icon.ico', '.')],
    hiddenimports=['fxapk_ui', 'fxapk_scan', 'fxapk_sql', 'fxapk_model'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['numpy', 'yaml', 'setuptools', 'pip', 'PIL',
              'customtkinter', 'pystray'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='fxapK',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    uac_admin=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['icon.ico'],
    version='fxapk_version.txt',
)
