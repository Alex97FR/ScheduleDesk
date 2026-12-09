"""Local credential protection using Windows DPAPI (CurrentUser scope)."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import os

DPAPI_PREFIX = "dpapi:v1:"
_DPAPI_ENTROPY = b"ScheduleDesk-DPAPI-v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_TOKEN_SECRET_FIELDS = ("access_token", "refresh_token", "id_token")


if os.name == "nt":
    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32

    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL

    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL

    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def _bytes_to_blob(raw_bytes: bytes) -> tuple[_DataBlob, ctypes.Array[ctypes.c_char]]:
    buffer = ctypes.create_string_buffer(raw_bytes)
    blob = _DataBlob(len(raw_bytes), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    return blob, buffer


def _dpapi_encrypt_bytes(raw_bytes: bytes) -> bytes:
    in_blob, _in_buf = _bytes_to_blob(raw_bytes)
    entropy_blob, _ent_buf = _bytes_to_blob(_DPAPI_ENTROPY)
    out_blob = _DataBlob()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "ScheduleDesk",
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise RuntimeError(f"DPAPI encryption failed (winerror={ctypes.GetLastError()})")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)


def _dpapi_decrypt_bytes(cipher_bytes: bytes) -> bytes:
    in_blob, _in_buf = _bytes_to_blob(cipher_bytes)
    entropy_blob, _ent_buf = _bytes_to_blob(_DPAPI_ENTROPY)
    out_blob = _DataBlob()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise RuntimeError("无法解密本机凭据，请重新配置或重新授权")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)


def is_protected_value(value: object) -> bool:
    return isinstance(value, str) and value.startswith(DPAPI_PREFIX)


def protect_secret(plaintext: str) -> str:
    """Encrypt a secret string using Windows DPAPI under the current user account."""
    secret = str(plaintext or "").strip()
    if not secret or is_protected_value(secret) or os.name != "nt":
        return secret
    encrypted = _dpapi_encrypt_bytes(secret.encode("utf-8"))
    return DPAPI_PREFIX + base64.b64encode(encrypted).decode("ascii")


def unprotect_secret(stored_value: str) -> str:
    """Decrypt a DPAPI-protected secret string, passing through legacy plaintext values."""
    value = str(stored_value or "").strip()
    if not value or not is_protected_value(value):
        return value
    if os.name != "nt":
        raise RuntimeError("无法解密本机凭据，请重新配置或重新授权")
    encoded = value[len(DPAPI_PREFIX):]
    try:
        cipher_bytes = base64.b64decode(encoded, validate=True)
    except Exception as error:
        raise RuntimeError("无法解密本机凭据，请重新配置或重新授权") from error
    return _dpapi_decrypt_bytes(cipher_bytes).decode("utf-8")


def protect_config_for_disk(config_obj: dict) -> dict:
    """Return a copy of config with sensitive credentials protected for disk persistence."""
    protected = dict(config_obj)
    protected["telegram_bot_token"] = protect_secret(str(protected.get("telegram_bot_token") or ""))
    gemini_cfg = dict(protected.get("gemini") or {})
    gemini_cfg["api_key"] = protect_secret(str(gemini_cfg.get("api_key") or ""))
    protected["gemini"] = gemini_cfg
    return protected


def strip_secrets_from_config(config_obj: dict) -> dict:
    """Return a copy of config with all sensitive credentials stripped for safe backups."""
    sanitized = dict(config_obj)
    sanitized["telegram_bot_token"] = ""
    gemini_cfg = dict(sanitized.get("gemini") or {})
    gemini_cfg["api_key"] = ""
    sanitized["gemini"] = gemini_cfg
    return sanitized


def protect_token_payload(token_obj: dict) -> dict:
    """Return a copy of OAuth token payload with token secrets DPAPI-protected."""
    protected = dict(token_obj)
    for field in _TOKEN_SECRET_FIELDS:
        raw = str(protected.get(field) or "").strip()
        if raw:
            protected[field] = protect_secret(raw)
    return protected


def unprotect_token_payload(raw_token: dict) -> dict:
    """Return a copy of OAuth token payload with DPAPI-protected token fields decrypted."""
    if not isinstance(raw_token, dict):
        raise ValueError("Invalid token payload")
    plain = dict(raw_token)
    for field in _TOKEN_SECRET_FIELDS:
        raw = str(plain.get(field) or "").strip()
        if raw:
            plain[field] = unprotect_secret(raw)
    return plain


def has_unprotected_config_secrets(raw_config: object) -> bool:
    if os.name != "nt" or not isinstance(raw_config, dict):
        return False
    bot_token = str(raw_config.get("telegram_bot_token") or "").strip()
    if bot_token and not is_protected_value(bot_token):
        return True
    gemini_cfg = raw_config.get("gemini")
    if isinstance(gemini_cfg, dict):
        api_key = str(gemini_cfg.get("api_key") or "").strip()
        if api_key and not is_protected_value(api_key):
            return True
    return False


def has_unprotected_token_secrets(raw_token: object) -> bool:
    if os.name != "nt" or not isinstance(raw_token, dict):
        return False
    for field in _TOKEN_SECRET_FIELDS:
        raw = str(raw_token.get(field) or "").strip()
        if raw and not is_protected_value(raw):
            return True
    return False
