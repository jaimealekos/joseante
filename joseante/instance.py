"""Instancia única: un servidor local recibe las URLs de nuevos lanzamientos.

El primer proceso en arrancar se queda con un socket TCP en ``127.0.0.1``. Los
lanzamientos posteriores (por ejemplo, desde el marcador de Brave) no abren una
ventana nueva: se conectan al socket y envían la URL, que el proceso principal
añade a su cola. ``acquire`` devuelve ``None`` si el puerto ya está ocupado, que
es la señal de que hay otra instancia viva.

El mismo puerto atiende también peticiones HTTP: el marcador de Brave hace un
``fetch`` a ``http://127.0.0.1:47821/add?url=<url codificada>`` y la instancia
responde ``204`` con las cabeceras CORS y de red privada que exige Chromium. Si
joseante no está abierto, el ``fetch`` falla y el marcador cae al protocolo
``ytdlp://``. Un mensaje que no empieza por ``GET `` u ``OPTIONS `` se trata como
texto crudo (el que envía ``send_url``). ``GET /add`` sin ``url`` responde ``400``.
"""

import os
import socket
import threading
import urllib.parse
from typing import Callable

DEFAULT_PORT = 47821
# Solo para pruebas del exe real: otro puerto, para no chocar con un joseante abierto.
PORT_ENV = "JOSEANTE_INSTANCE_PORT"

_HOST = "127.0.0.1"
_TIMEOUT = 3.0
_RECV_SIZE = 4096
_MAX_HTTP_SIZE = 16 * 1024
_HTTP_METHODS = (b"GET ", b"OPTIONS ")
_HEADER_END = b"\r\n\r\n"
_ADD_PATH = "/add"
_STATUS_NO_CONTENT = "204 No Content"
_STATUS_BAD_REQUEST = "400 Bad Request"
_STATUS_NOT_FOUND = "404 Not Found"
_BASE_HEADERS = (
    "Access-Control-Allow-Origin: *",
    "Access-Control-Allow-Private-Network: true",
    "Content-Length: 0",
    "Connection: close",
)
_PREFLIGHT_HEADERS = (
    "Access-Control-Allow-Methods: GET, OPTIONS",
    "Access-Control-Allow-Headers: *",
)


class InstanceError(Exception):
    """No se pudo arrancar o usar el servidor de instancia única."""


class SingleInstance:
    """Socket servidor que entrega por callback las URLs recibidas."""

    def __init__(self, server: socket.socket, port: int) -> None:
        self._server = server
        self._port = port
        self._thread: threading.Thread | None = None
        self._closed = False

    @property
    def port(self) -> int:
        """Puerto local en el que escucha esta instancia."""
        return self._port

    def listen(self, on_url: Callable[[str], None]) -> None:
        """Arranca el hilo que llama a ``on_url`` con cada URL recibida."""
        if self._thread is not None:
            raise InstanceError("el servidor ya está escuchando")
        self._thread = threading.Thread(
            target=self._serve,
            args=(on_url,),
            daemon=True,
            name="joseante-instance",
        )
        self._thread.start()

    def _serve(self, on_url: Callable[[str], None]) -> None:
        while not self._closed:
            try:
                connection, _ = self._server.accept()
            except OSError:
                return
            try:
                url = _handle_connection(connection)
            finally:
                connection.close()
            if url:
                on_url(url)

    def close(self) -> None:
        """Cierra el socket servidor; el hilo de escucha termina solo."""
        self._closed = True
        try:
            self._server.close()
        except OSError:
            pass


def _recv(connection: socket.socket) -> bytes:
    """Lee un trozo; un cliente parado o un error de socket cuentan como cierre."""
    try:
        return connection.recv(_RECV_SIZE)
    except OSError:
        return b""


def _handle_connection(connection: socket.socket) -> str:
    """Atiende una conexión y devuelve la URL recibida (vacía si no hay)."""
    connection.settimeout(_TIMEOUT)
    first = _recv(connection)
    if first.startswith(_HTTP_METHODS):
        return _handle_http(connection, first)
    return _read_message(connection, first)


def _read_message(connection: socket.socket, first: bytes) -> str:
    """Lee el resto hasta el cierre y devuelve todo el contenido como texto."""
    chunks = [first]
    while chunks[-1]:
        chunks.append(_recv(connection))
    return b"".join(chunks).decode("utf-8", errors="replace").strip()


def _read_http_head(connection: socket.socket, first: bytes) -> bytes | None:
    """Lee hasta el fin de cabeceras; ``None`` si supera el tope o se corta."""
    data = first
    while _HEADER_END not in data:
        if len(data) > _MAX_HTTP_SIZE:
            return None
        chunk = _recv(connection)
        if not chunk:
            return None
        data += chunk
    return data


def _http_response(status: str, extra_headers: tuple[str, ...] = ()) -> bytes:
    """Respuesta HTTP sin cuerpo, con las cabeceras de cierre y CORS."""
    lines = [f"HTTP/1.1 {status}", *_BASE_HEADERS, *extra_headers]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")


def _send_response(connection: socket.socket, response: bytes) -> None:
    """Envía la respuesta; si el cliente ya se fue, no hay nada que corregir."""
    try:
        connection.sendall(response)
    except OSError:
        pass


def _handle_http(connection: socket.socket, first: bytes) -> str:
    """Responde una petición HTTP del marcador y devuelve la URL de ``/add``."""
    head = _read_http_head(connection, first)
    if head is None:
        _send_response(connection, _http_response(_STATUS_BAD_REQUEST))
        return ""
    request_line = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = request_line.split(" ")
    method = parts[0]
    target = parts[1] if len(parts) > 1 else ""
    if method == "OPTIONS":
        _send_response(
            connection, _http_response(_STATUS_NO_CONTENT, _PREFLIGHT_HEADERS)
        )
        return ""
    parsed = urllib.parse.urlsplit(target)
    if method != "GET" or parsed.path != _ADD_PATH:
        _send_response(connection, _http_response(_STATUS_NOT_FOUND))
        return ""
    values = urllib.parse.parse_qs(parsed.query).get("url", [])
    url = values[0].strip() if values else ""
    status = _STATUS_NO_CONTENT if url else _STATUS_BAD_REQUEST
    _send_response(connection, _http_response(status))
    return url


def configured_port() -> int:
    """Puerto de la instancia única: `DEFAULT_PORT` salvo en las pruebas del exe."""
    return int(os.environ.get(PORT_ENV) or DEFAULT_PORT)


def acquire(port: int = DEFAULT_PORT) -> SingleInstance | None:
    """Intenta quedarse con el puerto local; ``None`` si ya hay otra instancia."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        server.bind((_HOST, port))
        server.listen(8)
    except OSError:
        server.close()
        return None
    return SingleInstance(server, port)


def send_url(url: str, port: int = DEFAULT_PORT) -> bool:
    """Entrega ``url`` a la instancia en curso; ``False`` si no está accesible."""
    if not url:
        return False
    try:
        with socket.create_connection((_HOST, port), timeout=_TIMEOUT) as connection:
            connection.sendall(url.encode("utf-8"))
    except OSError:
        return False
    return True
