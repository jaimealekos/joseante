"""Registro del protocolo `ytdlp://` y decodificación de su argumento URL."""

import sys
import urllib.parse
from pathlib import Path
from typing import Sequence

try:
    import winreg
except ImportError:  # pragma: no cover - winreg solo existe en Windows
    winreg = None  # type: ignore[assignment]

SCHEME = "ytdlp"
REGISTRY_KEY = r"Software\Classes\ytdlp"

# El mismo marcador que documenta README.md: la bienvenida lo enseña.
BOOKMARKLET = (
    "javascript:(function(){var u=location.href;function p(){var a=document.createElement('a');"
    "a.href='ytdlp://'+encodeURIComponent(u);document.body.appendChild(a);a.click();a.remove();}"
    "var c=new AbortController();setTimeout(function(){c.abort();},60000);fetch('http://127.0.0.1:47821/add?url='"
    "+encodeURIComponent(u),{mode:'no-cors',signal:c.signal}).catch(p);})();"
)

_PREFIX = SCHEME + "://"
_MISSING_URL_MESSAGE = "falta la URL tras ytdlp://"
_ICON_VALUE_SUFFIX = ",0"


class ProtocolError(Exception):
    """El registro del protocolo o el argumento URL no son válidos."""


def is_protocol_url(arg: str) -> bool:
    """Devuelve `True` si `arg` usa el esquema `ytdlp://`, sin distinguir mayúsculas."""
    return arg.lower().startswith(_PREFIX)


def _strip_trailing_slash(rest: str) -> str:
    """Quita la `/` final que Brave/Windows añaden a la forma toda codificada."""
    if rest.endswith("/") and "/" not in rest[:-1]:
        return rest[:-1]
    return rest


def parse_argument(arg: str) -> str:
    """Extrae la URL del argumento del protocolo.

    Quita `ytdlp://` y aplica `unquote` al resto completo, sin parsear la URL,
    para no romper enlaces con `?`, `&` o `:`. Si el resto termina en `/` y no
    tiene otra `/` sin codificar, se quita esa barra final. Un argumento sin el esquema se
    devuelve tal cual, lo que permite pasar una URL `http` normal.
    """
    if not arg:
        raise ProtocolError(_MISSING_URL_MESSAGE)
    if not is_protocol_url(arg):
        return arg
    decoded = urllib.parse.unquote(_strip_trailing_slash(arg[len(_PREFIX) :]))
    if not decoded:
        raise ProtocolError(_MISSING_URL_MESSAGE)
    return decoded


def register_extra_args() -> tuple[str, ...]:
    """Argumentos extra del registro: vacío si el ejecutable está congelado."""
    if getattr(sys, "frozen", False):
        return ()
    return ("-m", "joseante")


def build_command(executable: Path, extra_args: Sequence[str] = ()) -> str:
    """Cadena para `shell\\open\\command`, con cada parte entre comillas dobles.

    `extra_args` se coloca entre el ejecutable y el comodín `"%1"`.
    """
    parts = [f'"{executable}"']
    parts.extend(f'"{arg}"' for arg in extra_args)
    parts.append('"%1"')
    return " ".join(parts)


def _write_registry(executable: Path, command: str) -> None:
    """Crea en HKCU las claves del protocolo y escribe sus valores."""
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY) as key:
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(
        winreg.HKEY_CURRENT_USER, REGISTRY_KEY + r"\DefaultIcon"
    ) as key:
        winreg.SetValueEx(
            key, "", 0, winreg.REG_SZ, f'"{executable}"{_ICON_VALUE_SUFFIX}'
        )
    with winreg.CreateKey(
        winreg.HKEY_CURRENT_USER, REGISTRY_KEY + r"\shell\open\command"
    ) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, command)


def register(executable: Path, extra_args: Sequence[str] = ()) -> None:
    """Registra `ytdlp://` en HKCU apuntando a `executable`.

    Idempotente: sobrescribe los valores existentes. Lanza `ProtocolError` si el
    ejecutable no existe o si `winreg` no puede escribir (permisos).
    """
    if not executable.exists():
        raise ProtocolError(
            f"El ejecutable {executable} no existe; ejecuta --register desde el exe real"
        )
    if winreg is None:
        raise ProtocolError("winreg no está disponible; el registro requiere Windows")
    command = build_command(executable, extra_args)
    try:
        _write_registry(executable, command)
    except OSError as exc:
        raise ProtocolError(str(exc)) from exc
