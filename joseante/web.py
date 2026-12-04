"""Peticiones HTTP GET mínimas con la biblioteca estándar."""

import json
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Callable

from . import proc

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
TIMEOUT_SECONDS = 30
CHUNK_SIZE = 64 * 1024

CURL_EXE = r"C:\Windows\System32\curl.exe"

_ACCEPT_LANGUAGE = "es-ES,es;q=0.9,en;q=0.8"
_CURL_MISSING_MESSAGE = (
    "No se encuentra curl.exe; hace falta para leer páginas de Bandcamp "
    "(viene con Windows 10/11)."
)


class WebError(Exception):
    """No se pudo completar la petición HTTP."""


class _Cancelled(Exception):
    """Marca interna para distinguir la cancelación de un fallo de red."""


def fetch_text(
    url: str,
    *,
    timeout: float = TIMEOUT_SECONDS,
    headers: dict[str, str] | None = None,
) -> str:
    """Descarga el texto de una página y lo decodifica.

    `headers` se suman a las cabeceras comunes y las pisan si coinciden; sus
    valores nunca aparecen en los mensajes de error.
    """
    request = urllib.request.Request(url, headers={**_headers(), **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            charset = _charset(response.headers)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
        raise WebError(_message(url, exc)) from exc
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def fetch_to_file(
    url: str,
    dest: Path,
    *,
    on_progress: Callable[[int, int | None], None] | None = None,
    cancel: threading.Event | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> Path:
    """Descarga un fichero a `dest` y devuelve la ruta final."""
    dest = Path(dest)
    part = dest.with_name(dest.name + ".part")
    request = urllib.request.Request(url, headers=_headers())
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            total = _content_length(response.headers)
            received = 0
            with open(part, "wb") as handle:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise _Cancelled()
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    handle.write(chunk)
                    received += len(chunk)
                    if on_progress is not None:
                        on_progress(received, total)
        part.replace(dest)
    except _Cancelled:
        _remove(part)
        raise WebError("cancelado")
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
        _remove(part)
        raise WebError(_message(url, exc)) from exc
    except Exception:
        _remove(part)
        raise
    return dest


def fetch_text_curl(url: str, *, timeout: float = TIMEOUT_SECONDS) -> str:
    """Descarga el texto de una página con el `curl.exe` de Windows.

    Bandcamp responde a `urllib` con una página antibot ("Client Challenge"),
    pero el `curl.exe` de Windows (Schannel) recibe la página real.
    """
    return _run_curl(url, _curl_args(url, timeout, follow=True))


def post_json_curl(url: str, payload: dict, *, timeout: float = TIMEOUT_SECONDS) -> str:
    """Envía `payload` como JSON por POST con el `curl.exe` de Windows."""
    data = json.dumps(payload).encode("utf-8")
    extra = ["-H", "Content-Type: application/json", "--data-binary", "@-"]
    return _run_curl(url, _curl_args(url, timeout, follow=False, extra=extra), data=data)


def _curl_args(
    url: str, timeout: float, *, follow: bool, extra: list[str] | None = None
) -> list[str]:
    """Construye la orden de curl común a los GET y al POST."""
    args = [_curl_path(), "-sS"]
    if follow:
        args.append("-L")
    args += [
        "--fail",
        "--compressed",
        "--max-time",
        str(timeout),
        "-A",
        USER_AGENT,
        "-H",
        f"Accept-Language: {_ACCEPT_LANGUAGE}",
    ]
    if extra:
        args += extra
    args.append(url)
    return args


def _run_curl(url: str, args: list[str], *, data: bytes | None = None) -> str:
    """Ejecuta curl y devuelve su salida como texto UTF-8."""
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            creationflags=proc.creation_flags(),
            input=data,
        )
    except OSError as exc:
        raise WebError(_message(url, exc)) from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        if not detail:
            detail = f"código de salida {result.returncode}"
        raise WebError(
            f"No se pudo descargar {url}: {detail}. "
            "Comprueba la conexión o el enlace."
        )
    return result.stdout.decode("utf-8", errors="replace")


def _curl_path() -> str:
    """Ruta a `curl.exe`: la de Windows o la del PATH; `WebError` si no hay."""
    if Path(CURL_EXE).exists():
        return CURL_EXE
    found = shutil.which("curl")
    if found:
        return found
    raise WebError(_CURL_MISSING_MESSAGE)


def _headers() -> dict[str, str]:
    """Cabeceras comunes a todas las peticiones."""
    return {"User-Agent": USER_AGENT, "Accept-Language": _ACCEPT_LANGUAGE}


def _charset(headers) -> str:
    """Extrae el `charset` del `Content-Type`; UTF-8 si falta."""
    message = Message()
    message["content-type"] = headers.get("Content-Type", "") or ""
    return message.get_content_charset() or "utf-8"


def _content_length(headers) -> int | None:
    """Devuelve el `Content-Length` como entero; `None` si falta o no es número."""
    value = headers.get("Content-Length")
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _message(url: str, exc: Exception) -> str:
    """Mensaje de error común, con código HTTP si lo hay."""
    if isinstance(exc, urllib.error.HTTPError):
        cause = f"HTTP {exc.code}"
    else:
        cause = str(exc) or exc.__class__.__name__
    return f"No se pudo descargar {url}: {cause}. Comprueba la conexión o el enlace."


def _remove(path: Path) -> None:
    """Borra el fichero parcial si existe, sin tapar el error original."""
    try:
        path.unlink()
    except OSError:
        pass
