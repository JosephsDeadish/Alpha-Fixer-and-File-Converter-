import sys
import types
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import PyInstaller.compat

from src.version import (
    APP_DISPLAY_NAME, APP_INTERNAL_NAME, ORG_NAME, __version__, __version_tuple__,
)


def test_windows_version_resource_uses_central_brand():
    with ExitStack() as stack:
        if sys.platform != "win32":
            stack.enter_context(patch.dict(sys.modules, {"pefile": types.ModuleType("pefile")}))
            stack.enter_context(patch.object(PyInstaller.compat, "win32api", create=True))
        from scripts.windows_version_info import windows_version_info

        resource = windows_version_info()
        assert resource.toRaw()

    strings = {item.name: item.val for item in resource.kids[0].kids[0].kids}
    major, minor, patch_version = __version_tuple__
    assert resource.ffi.fileVersionMS == major << 16 | minor
    assert resource.ffi.fileVersionLS == patch_version << 16
    assert resource.ffi.productVersionMS == resource.ffi.fileVersionMS
    assert resource.ffi.productVersionLS == resource.ffi.fileVersionLS
    assert strings == {
        "CompanyName": ORG_NAME,
        "FileDescription": APP_DISPLAY_NAME,
        "FileVersion": __version__,
        "InternalName": APP_INTERNAL_NAME,
        "OriginalFilename": f"{APP_INTERNAL_NAME}.exe",
        "ProductName": APP_DISPLAY_NAME,
        "ProductVersion": __version__,
    }


def test_both_release_specs_attach_windows_version_resource():
    root = Path(__file__).resolve().parents[1]
    for spec in ("alpha_fixer.spec", "alpha_fixer_onefile.spec"):
        assert 'version=windows_version_info() if sys.platform == "win32" else None' in (
            root / spec
        ).read_text()
