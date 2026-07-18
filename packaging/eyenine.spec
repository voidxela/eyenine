# Build with: pyinstaller --clean --noconfirm packaging/eyenine.spec
from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

root = Path(SPECPATH).parent.parent
exe_icon = str(root / "packaging" / "icons" / "eyenine.ico") if sys.platform == "win32" else None

a = Analysis(
    [str(root / "packaging" / "entrypoint.py")],
    pathex=[str(root / "src")],
    binaries=[],
    datas=collect_data_files("eyenine"),
    hiddenimports=collect_submodules("keyring.backends"),
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="EyeNine",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    icon=exe_icon,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=True, name="EyeNine")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="EyeNine.app",
        icon=str(root / "packaging" / "icons" / "eyenine.icns"),
        bundle_identifier="app.eyenine.monitor",
        info_plist={
            "CFBundleDisplayName": "EyeNine",
            "LSMinimumSystemVersion": "12.0",
            "NSHumanReadableCopyright": "Copyright © EyeNine contributors",
        },
    )
