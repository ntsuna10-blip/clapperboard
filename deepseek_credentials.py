"""Windows Credential Manager reader for the DeepSeek provider."""
from __future__ import annotations
import ctypes
import ctypes.wintypes as wintypes
TARGET = "Clapperboard/DeepSeek/APIKey"
BASE_URL = "https://api.deepseek.com"
MODEL = "deepseek-flash"
ADVANCED_MODEL = "deepseek-v4-pro"
class _Credential(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.c_void_p), ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
_advapi32.CredReadW.restype = wintypes.BOOL
_advapi32.CredFree.argtypes = [ctypes.c_void_p]
_advapi32.CredFree.restype = None
def read_api_key() -> str | None:
    pointer = ctypes.c_void_p()
    if not _advapi32.CredReadW(TARGET, 1, 0, ctypes.byref(pointer)):
        return None
    try:
        credential = ctypes.cast(pointer, ctypes.POINTER(_Credential)).contents
        raw = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
        value = raw.decode("utf-16-le").strip()
        return value or None
    finally:
        _advapi32.CredFree(pointer)
def available() -> str | None:
    return None if read_api_key() else "DEEPSEEK_DISABLED_OR_NO_KEY"
