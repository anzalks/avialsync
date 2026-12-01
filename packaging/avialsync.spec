# -*- mode: python ; coding: utf-8 -*-
import re
import sys
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

# PyInstaller supplies SPECPATH as the directory containing this spec.
project_root = Path(SPECPATH).parent
icon_extension = ".ico" if sys.platform == "win32" else ".icns" if sys.platform == "darwin" else ".png"
application_icon = project_root / "packaging" / {
    ".ico": "windows",
    ".icns": "macos",
    ".png": "linux",
}[icon_extension] / f"avialsync{icon_extension}"

hidden_imports = []
hidden_imports += collect_submodules('avialsync')
hidden_imports += [
    'PySide6',
    'pyqtgraph',
    'av',
    'polars',
    'numpy',
    'aiohttp',
    'fsspec.implementations.http',
]
hidden_imports += collect_submodules('zarr.codecs')
hidden_imports += collect_submodules('numcodecs')
hidden_imports += collect_submodules('neo.rawio')

extra_datas = (
    copy_metadata('avialsync')
    + copy_metadata('zarr')
    + copy_metadata('numcodecs')
)
try:
    distribution('tzdata')
except PackageNotFoundError:
    pass
else:
    hidden_imports += collect_submodules('tzdata')
    extra_datas += collect_data_files('tzdata')


def license_datas(package):
    """Bundle the installed wheel's actual license notices with its code."""
    dist = distribution(package)
    notices = []
    for relative in dist.files or []:
        parts = relative.parts
        if "licenses" not in parts:
            continue
        suffix = Path(*parts[parts.index("licenses") + 1 :])
        notices.append((str(dist.locate_file(relative)), str(Path("licenses") / package / suffix.parent)))
    if not notices:
        raise RuntimeError(f"{package} has no installed license files to bundle")
    return notices

a = Analysis(
    [str(project_root / 'src' / 'avialsync' / '__main__.py')],
    pathex=[str(project_root / 'src')],
    binaries=[],
    datas=[
        (str(project_root / "src" / "avialsync" / "resources" / "avialsync.png"), "avialsync/resources"),
        (str(project_root / "CITATION.cff"), "avialsync/resources"),
        (str(project_root / "LICENSE"), "."),
    ]
    + extra_datas
    + license_datas("h5py")
    + license_datas("tifffile")
    + license_datas("zarr")
    + license_datas("fsspec")
    + license_datas("aiohttp"),
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=None)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='avialsync',
    icon=str(application_icon),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX corrupts Windows Control Flow Guard / Qt6 / PyAV DLLs and invalidates
    # Mach-O code signatures on macOS.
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
    name='avialsync',
)

if sys.platform == "darwin":
    # A one-directory tree is not a launchable macOS application: double-clicking
    # its plain executable in Finder opens Terminal instead of the app. The disk
    # image ships this .app; COLLECT stays for the smoke test and other platforms.
    version_source = (project_root / "src" / "avialsync" / "__init__.py").read_text(encoding="utf-8")
    version_match = re.search(r'^__version__ = "([^"]+)"', version_source, re.MULTILINE)
    if version_match is None:
        raise RuntimeError("src/avialsync/__init__.py declares no __version__")
    full_version = version_match.group(1)
    # CFBundleShortVersionString takes the numeric release only; a PEP 440
    # pre-release suffix such as "0.1.0b4" is not a valid value for it.
    release_version = re.match(r"\d+(?:\.\d+)*", full_version).group(0)
    app = BUNDLE(
        coll,
        name='AvialSync.app',
        icon=str(application_icon),
        bundle_identifier='io.github.anzalks.avialsync',
        version=full_version,
        info_plist={
            'CFBundleName': 'AvialSync',
            'CFBundleDisplayName': 'AvialSync',
            'CFBundleShortVersionString': release_version,
            'CFBundleVersion': full_version,
            'NSPrincipalClass': 'NSApplication',
            'NSHighResolutionCapable': True,
            'LSApplicationCategoryType': 'public.app-category.education',
            'CFBundleDocumentTypes': [
                {
                    'CFBundleTypeName': 'AvialSync Session',
                    'CFBundleTypeExtensions': ['avv'],
                    'CFBundleTypeRole': 'Editor',
                }
            ],
        },
    )
