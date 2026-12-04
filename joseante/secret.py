"""Cifrado de secretos con DPAPI de Windows (solo descifrables por el mismo usuario).

El texto cifrado se guarda como ``dpapi:<base64>`` para distinguirlo de un valor
antiguo en claro, que se acepta tal cual y se cifra en el siguiente guardado.
"""

import base64
import ctypes
from ctypes import wintypes

PREFIX = "dpapi:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class SecretError(Exception):
    """DPAPI no pudo cifrar o descifrar el secreto."""


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> tuple[_Blob, ctypes.Array]:
    buffer = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _call(function_name: str, data: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    source, _keep = _blob(data)
    result = _Blob()
    function = getattr(crypt32, function_name)
    ok = function(
        ctypes.byref(source), None, None, None, None,
        _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(result),
    )
    if not ok:
        raise SecretError(f"{function_name} falló (error de Windows {ctypes.GetLastError()})")
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        kernel32.LocalFree(result.pbData)


def protect(text: str) -> str:
    """Cifra ``text``; la cadena vacía queda vacía."""
    if not text:
        return ""
    return PREFIX + base64.b64encode(_call("CryptProtectData", text.encode("utf-8"))).decode("ascii")


def unprotect(stored: str) -> str:
    """Descifra un valor guardado; uno sin prefijo se devuelve tal cual (valor antiguo en claro).

    Lanza `SecretError` si el valor está cifrado pero no se puede descifrar (otro
    usuario u otro equipo, o texto dañado).
    """
    if not stored.startswith(PREFIX):
        return stored
    try:
        raw = base64.b64decode(stored[len(PREFIX):], validate=True)
    except ValueError as exc:
        raise SecretError("el valor cifrado no es base64 válido") from exc
    return _call("CryptUnprotectData", raw).decode("utf-8")
