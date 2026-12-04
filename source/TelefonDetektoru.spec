# -*- mode: python ; coding: utf-8 -*-
import datetime

# Yığılma vaxtı EXE-nin içinə yazılır — başlıqdakı versiya çipi bunu göstərir
with open('build_stamp.txt', 'w', encoding='utf-8') as _f:
    _f.write(datetime.datetime.now().strftime('%d.%m.%y %H:%M'))

a = Analysis(
    ['telefon_detektoru.py'],
    pathex=[],
    binaries=[],
    datas=[('phone_models.json.gz', '.'), ('apple_models.json.gz', '.'), ('build_stamp.txt', '.')],
    hiddenimports=['win32timezone', 'wmi', 'win32com', 'win32com.client', 'serial', 'serial.tools', 'serial.tools.list_ports', 'comtypes', 'comtypes.client', 'comtypes.stream'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
    name='TelefonDetektoru',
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
    icon='../assets/logo.ico',
    uac_admin=True,
)
