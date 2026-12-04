# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.utils.hooks import collect_all

datas = [(os.path.join(SPECPATH, '..', 'hud_template.html'), '.')]
binaries = []
hiddenimports = []
# playwright (a 94 MB node.exe plus its driver) used to be bundled for the
# video export. That UI is gone; the HUD is used live in OBS. Left out, and
# excluded below so a stray import cannot pull it back in.


a = Analysis(
    ['../hudplayer.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # scipy: vcrdecode does its nearest-point search in numpy alone, so the
    # 100+ MB of scipy has no business in here.
    excludes=['playwright', 'scipy'],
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
    name='SkrHudPlayer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=r"icon\skr.ico",
)
