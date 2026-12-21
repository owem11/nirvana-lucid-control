# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 6 --onedir windowed build specification for Nirvana Lucid Control."""

from PyInstaller.utils.hooks import collect_all, collect_submodules

block_cipher = None

# Explicit datas whitelist only — never bundle repo root, config.json, captures, or tests.
datas = [
    ("assets", "assets"),
    ("protocol_config.json", "."),
    ("config.example.json", "."),
]
binaries = []
hiddenimports = [
    "app.version",
    "app.core.paths",
    "pycaw.callbacks",
    "pycaw.constants",
    "pycaw.pycaw",
    "comtypes.client",
    "comtypes.stream",
    "psutil",
]

# Collect WinRT namespace packages used by Bluetooth Classic SDP, BLE, and SMTC media controls.
_winrt_pkgs = [
    "winrt.runtime",
    "winrt.windows.foundation",
    "winrt.windows.foundation.collections",
    "winrt.windows.media.control",
    "winrt.windows.storage.streams",
    "winrt.windows.devices.bluetooth",
    "winrt.windows.devices.bluetooth.advertisement",
    "winrt.windows.devices.bluetooth.genericattributeprofile",
    "winrt.windows.devices.bluetooth.rfcomm",
    "winrt.windows.devices.enumeration",
    "winrt.windows.devices.radios",
    "winrt.windows.networking",
    "winrt.windows.networking.sockets",
]
for pkg in _winrt_pkgs:
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

# Collect bleak Windows backend submodules/data cleanly.
try:
    d, b, h = collect_all("bleak")
    datas += d
    binaries += b
    hiddenimports += h
except Exception:
    hiddenimports += collect_submodules("bleak")

# Exclude heavy packages not imported by this app.
excludes = [
    "tkinter",
    "matplotlib",
    "numpy",
    "scipy",
    "pandas",
    "torch",
    "cv2",
    "pytest",
    "PyQt6.QtWebEngineCore",
    "PyQt6.QtWebEngineWidgets",
    "PyQt6.Qt3DCore",
    "PyQt6.QtQml",
    "PyQt6.QtQuick",
    "PyQt6.QtSql",
]

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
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
    name="NirvanaLucidControl",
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
    icon="assets/app_icon.ico",
    version="version_info.txt",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="NirvanaLucidControl",
)
