# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 설정: Steady 맥 앱
from steady.gui import VERSION

a = Analysis(
    ["app_main.py"],
    pathex=["."],
    datas=[],
    hiddenimports=["telemetry_parser", "cv2", "numpy", "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets"],
    excludes=["tkinter", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.Qt3DCore",
              "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtPdf", "PySide6.QtCharts", "PySide6.QtDataVisualization",
              "matplotlib", "scipy", "pandas"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Steady", console=False,
          argv_emulation=False, target_arch="arm64")
coll = COLLECT(exe, a.binaries, a.datas, name="Steady")
app = BUNDLE(
    coll,
    name="Steady.app",
    icon="build/Steady.icns",
    bundle_identifier="xyz.filmitda.steady",
    version=VERSION,
    info_plist={
        "CFBundleDisplayName": "Steady",
        "CFBundleName": "Steady",
        "CFBundleShortVersionString": VERSION,
        "LSMinimumSystemVersion": "13.0",
        "NSHighResolutionCapable": True,
        "CFBundleDocumentTypes": [{
            "CFBundleTypeName": "Video",
            "CFBundleTypeRole": "Viewer",
            "LSItemContentTypes": ["public.movie", "public.mpeg-4", "com.apple.quicktime-movie"],
        }],
    },
)
