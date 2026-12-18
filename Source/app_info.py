"""Single source of application identity and Windows build metadata."""
from __future__ import annotations

import ctypes
import os
import struct
import sys
from pathlib import Path

APP_NAME = "Telegram Desktop File Downloader"
APP_VERSION = (1, 0, 0, 0)
COMPANY_NAME = "ElektroStudios"
EXECUTABLE_NAME = "Telegram Desktop File Downloader.exe"
SMOKE_REPORT_FILENAME = "smoke-report.json"


def version_text(version: tuple[int, int, int, int], *, short: bool = False) -> str:
    """Return the four-part file version or the three-part display version."""
    return ".".join(str(part) for part in (version[:3] if short else version))


def application_directory() -> Path:
    """Keep portable settings beside the executable, not in PyInstaller's assets."""
    return Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent


def asset_path(name: str) -> Path:
    """Resolve an asset in source mode or the bundled PyInstaller data folder."""
    return Path(__file__).resolve().parent / "Assets" / name


def read_windows_file_version(path: Path) -> tuple[int, int, int, int]:
    """Read the actual executable's VS_FIXEDFILEINFO file version."""
    from ctypes import wintypes

    api = ctypes.WinDLL("version", use_last_error=True)
    api.GetFileVersionInfoSizeW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD))
    api.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    api.GetFileVersionInfoW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p)
    api.GetFileVersionInfoW.restype = wintypes.BOOL
    api.VerQueryValueW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT))
    api.VerQueryValueW.restype = wintypes.BOOL
    ignored = wintypes.DWORD()
    size = api.GetFileVersionInfoSizeW(str(path), ctypes.byref(ignored))
    if not size:
        raise OSError(f"Could not read the file version resource: {path}")
    buffer = ctypes.create_string_buffer(size)
    if not api.GetFileVersionInfoW(str(path), 0, size, buffer):
        raise ctypes.WinError(ctypes.get_last_error())
    pointer = ctypes.c_void_p()
    length = wintypes.UINT()
    if not api.VerQueryValueW(buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)) or not pointer.value or length.value < 52:
        raise ValueError(f"Invalid VS_FIXEDFILEINFO resource: {path}")
    fields = (ctypes.c_uint32 * 13).from_address(pointer.value)
    if fields[0] != 0xFEEF04BD:
        raise ValueError(f"Invalid version resource signature: {path}")
    ms, ls = fields[2], fields[3]
    return ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF


def application_version() -> tuple[int, int, int, int]:
    """Use PE metadata in a Windows bundle and source metadata otherwise."""
    if os.name == "nt" and getattr(sys, "frozen", False):
        return read_windows_file_version(Path(sys.executable))
    return APP_VERSION


def window_title_text() -> str:
    """Describe the running process, not the architecture of its host OS."""
    bits = struct.calcsize("P") * 8
    return f"{APP_NAME} {version_text(application_version(), short=True)} ({bits}-bit)"
