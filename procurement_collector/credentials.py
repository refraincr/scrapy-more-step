"""Store operator-selected model settings in Windows Credential Manager."""

import ctypes
import json
from ctypes import wintypes

from .model import ModelSettings

_TARGET = "procurement-notice-collector/model"
_GENERIC = 1
_PERSIST_LOCAL_MACHINE = 2
_NOT_FOUND = 1168


class _Credential(ctypes.Structure):
    # The field order matches the Win32 CREDENTIALW layout.
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


def load_saved_model() -> ModelSettings | None:
    api = ctypes.WinDLL("Advapi32", use_last_error=True)
    pointer = ctypes.POINTER(_Credential)()
    api.CredReadW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(type(pointer)))
    api.CredReadW.restype = wintypes.BOOL
    api.CredFree.argtypes = (ctypes.c_void_p,)
    api.CredFree.restype = None
    if not api.CredReadW(_TARGET, _GENERIC, 0, ctypes.byref(pointer)):
        error = ctypes.get_last_error()
        if error == _NOT_FOUND:
            return None
        raise ctypes.WinError(error)
    try:
        account = pointer.contents
        data = ctypes.string_at(account.CredentialBlob, account.CredentialBlobSize)
    finally:
        api.CredFree(pointer)
    try:
        base_url, model_name, api_key = json.loads(data)
        if all(isinstance(value, str) and value for value in (base_url, model_name, api_key)):
            return ModelSettings(base_url, model_name, api_key)
    except (ValueError, TypeError):
        pass
    raise ValueError("保存的模型凭据格式无效。")


def save_model_credential(settings: ModelSettings) -> None:
    api = ctypes.WinDLL("Advapi32", use_last_error=True)
    api.CredWriteW.argtypes = (ctypes.POINTER(_Credential), wintypes.DWORD)
    api.CredWriteW.restype = wintypes.BOOL
    data = json.dumps([settings.base_url, settings.model_name, settings.api_key], ensure_ascii=False).encode("utf-8")
    blob = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    credential = _Credential(
        Type=_GENERIC,
        TargetName=_TARGET,
        CredentialBlobSize=len(data),
        CredentialBlob=ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte)),
        Persist=_PERSIST_LOCAL_MACHINE,
        UserName="API key",
    )
    if not api.CredWriteW(ctypes.byref(credential), 0):
        raise ctypes.WinError(ctypes.get_last_error())


def forget_model_credential() -> None:
    api = ctypes.WinDLL("Advapi32", use_last_error=True)
    api.CredDeleteW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD)
    api.CredDeleteW.restype = wintypes.BOOL
    if not api.CredDeleteW(_TARGET, _GENERIC, 0):
        error = ctypes.get_last_error()
        if error != _NOT_FOUND:
            raise ctypes.WinError(error)
