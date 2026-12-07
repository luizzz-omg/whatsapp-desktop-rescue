"""Small Windows API wrappers (ctypes). Only available on Windows."""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

IS_WINDOWS = sys.platform == "win32"


def require_windows() -> None:
    if not IS_WINDOWS:
        raise RuntimeError("Esta función solo funciona en Windows, donde está instalado WhatsApp Desktop.")


def dpapi_ng_protect(data: bytes, descriptor: str = "LOCAL=user") -> bytes:
    """NCryptProtectSecret with a protection descriptor (DPAPI-NG). Returns the protected blob."""
    require_windows()
    ncrypt = ctypes.WinDLL("ncrypt.dll")
    kernel32 = ctypes.WinDLL("kernel32.dll")
    h = ctypes.c_void_p()
    rc = ncrypt.NCryptCreateProtectionDescriptor(ctypes.c_wchar_p(descriptor), 0, ctypes.byref(h))
    if rc:
        raise OSError(f"NCryptCreateProtectionDescriptor falló ({rc:#x})")
    try:
        buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        out = ctypes.c_void_p(); out_len = wintypes.ULONG()
        rc = ncrypt.NCryptProtectSecret(h, 0, buf, len(data), None, None, ctypes.byref(out), ctypes.byref(out_len))
        if rc:
            raise OSError(f"NCryptProtectSecret falló ({rc:#x})")
        try:
            return ctypes.string_at(out, out_len.value)
        finally:
            kernel32.LocalFree(out)
    finally:
        ncrypt.NCryptCloseProtectionDescriptor(h)


def offline_device_id(salt: bytes) -> bytes:
    """GetOfflineDeviceUniqueID (clipc.dll): a per-device identifier, 32 bytes."""
    require_windows()
    clipc = ctypes.WinDLL("clipc.dll")
    size = wintypes.DWORD(32); method = wintypes.DWORD(0)
    out = (ctypes.c_ubyte * 32)()
    salt_buf = (ctypes.c_ubyte * len(salt)).from_buffer_copy(salt)
    rc = clipc.GetOfflineDeviceUniqueID(len(salt), salt_buf, ctypes.byref(method), ctypes.byref(size), out, 0, 0)
    if rc < 0 or size.value != 32:
        raise OSError(f"GetOfflineDeviceUniqueID falló ({rc & 0xFFFFFFFF:#x})")
    return bytes(out)


def open_shared(path: str | os.PathLike):
    """Open a file for reading while another process (WhatsApp) keeps it open for writing."""
    if not IS_WINDOWS:
        return open(path, "rb")
    import _winapi
    import msvcrt
    handle = _winapi.CreateFile(str(path), 0x80000000, 7, 0, 3, 0x80, 0)
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), "rb")
