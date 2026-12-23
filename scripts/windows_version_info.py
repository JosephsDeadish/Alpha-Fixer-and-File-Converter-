"""Windows executable version information for both release bundles."""

from src.version import APP_DISPLAY_NAME, APP_INTERNAL_NAME, ORG_NAME, __version__, __version_tuple__


def windows_version_info():
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable,
        VarFileInfo, VarStruct, VSVersionInfo,
    )

    version = (*__version_tuple__, 0)
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=version, prodvers=version),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("CompanyName", ORG_NAME),
                StringStruct("FileDescription", APP_DISPLAY_NAME),
                StringStruct("FileVersion", __version__),
                StringStruct("InternalName", APP_INTERNAL_NAME),
                StringStruct("OriginalFilename", f"{APP_INTERNAL_NAME}.exe"),
                StringStruct("ProductName", APP_DISPLAY_NAME),
                StringStruct("ProductVersion", __version__),
            ])]),
            VarFileInfo([VarStruct("Translation", [1033, 1200])]),
        ],
    )
