# PyInstaller one-folder build. Windows 10/11 x64 and the official
# Microsoft Visual C++ x64 v14 redistributable are prerequisites.
from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).parent
sys.path.insert(0, str(root / "tools"))
sys.path.insert(0, str(root))
from windows_runtime_policy import without_prerequisites

a = Analysis(
    [str(root / "tools" / "windows_exe_entry.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[
        (str(root / "moonanchor" / "assets"), "moonanchor/assets"),
        (str(root / "moonanchor" / "studio_assets"), "moonanchor/studio_assets"),
    ],
    hiddenimports=collect_submodules("moonanchor"),
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
a.binaries, external_binaries = without_prerequisites(a.binaries)
a.datas, external_data = without_prerequisites(a.datas)
for entry in external_binaries + external_data:
    print("Windows prerequisite supplied by target system:", entry[0])
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="moonanchor",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="moonanchor")
