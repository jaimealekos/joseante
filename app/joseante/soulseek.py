"""Cliente del proceso auxiliar `joseante-slsk.exe` y límite de ritmo de búsquedas.

Habla por JSON línea a línea con el puente (protocolo en
``slskpuente/main.go``). Es seguro entre hilos: varias búsquedas y
descargas a la vez, con las respuestas repartidas por ``id``. La contraseña viaja
solo por stdin y se borra de cualquier texto de error.
"""

import contextlib
import json
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import Callable

from . import proc

BRIDGE_NAME = "joseante-slsk.exe"
QUALITY_FLAC_ONLY = "flac"
QUALITY_FLAC_PREFERRED = "flacPreferido"
QUALITY_ANY = "cualquiera"
SEARCHES_PER_WINDOW = 34  # búsquedas admitidas por ventana
SEARCH_WINDOW_SECONDS = 220.0  # ventana del límite; pasarlo arriesga un veto temporal del servidor
CONNECT_TIMEOUT_SECONDS = 30
_BUSY_RETRIES = 3  # reintentos de una búsqueda rechazada con `busy`
_BUSY_RETRY_SECONDS = 5.0

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEV_BRIDGE_FOLDER = "slskpuente"
_DEFAULT_PORT = 2234
_DEFAULT_WAIT_SECONDS = 180
_STDERR_LINES = 50
_STDERR_DRAIN_SECONDS = 1.0  # margen para leer stderr de un puente que acaba de morir
_CLOSE_WAIT_SECONDS = 5
_LIMITER_POLL_SECONDS = 0.25  # cada cuánto mira `cancel` el limitador mientras espera
_RESPONSE_POLL_SECONDS = 0.1  # cada cuánto mira `cancel` una espera de respuesta
_SECRET_MASK = "***"
_PHASE_QUEUED = "en-cola"
_UNKNOWN_PLACE = -1
_STATE_KICKED = "expulsado"
_KICKED_TEXT = "Otro programa ha abierto esta cuenta de Soulseek."
_UNKNOWN_CODE = "unknown"


class SoulseekError(Exception):
    """Fallo del puente o del cliente; `code` es el código del protocolo,
    o ``no_bridge`` y ``bridge_died``."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def _cancelled_error() -> SoulseekError:
    return SoulseekError("cancelled", "Operación de Soulseek cancelada.")


@dataclass(frozen=True)
class SoulseekSettings:
    """Cuenta y preferencias de Soulseek."""

    user: str
    password: str = field(repr=False)
    port: int = _DEFAULT_PORT
    quality: str = QUALITY_FLAC_PREFERRED
    wait_seconds: int = _DEFAULT_WAIT_SECONDS  # sin recibir bytes antes de dar por perdida una fuente


@dataclass(frozen=True)
class SearchResult:
    """Resultado de una búsqueda; `sources` son `puntuacion.Fuente` tal como llegan."""

    responses: int
    sent: tuple[str, ...]
    sources: tuple[dict, ...]


@dataclass(frozen=True)
class TransferState:
    """Último progreso conocido de una descarga."""

    phase: str
    bytes: int
    total: int
    speed: int
    place: int
    wait: str


class SearchLimiter:
    """Ventana deslizante de búsquedas contra el límite del servidor."""

    def __init__(
        self,
        limit=SEARCHES_PER_WINDOW,
        window=SEARCH_WINDOW_SECONDS,
        clock=time.monotonic,
        sleep=time.sleep,
    ):
        self._limit = limit
        self._window = window
        self._clock = clock
        self._sleep = sleep
        self._stamps: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self, cancel: threading.Event | None = None) -> None:
        """Reserva una búsqueda; bloquea si la ventana está llena.

        Lanza `SoulseekError("cancelled")` si `cancel` se activa durante la espera.
        """
        while True:
            if cancel is not None and cancel.is_set():
                raise _cancelled_error()
            with self._lock:
                now = self._clock()
                while self._stamps and self._stamps[0] + self._window <= now:
                    self._stamps.popleft()
                if len(self._stamps) < self._limit:
                    self._stamps.append(now)
                    return
                remaining = self._stamps[0] + self._window - now
            self._sleep(min(remaining, _LIMITER_POLL_SECONDS))

    def charge(self, extra: int) -> None:
        """Descuenta las variantes enviadas de más sobre lo ya reservado."""
        if extra <= 0:
            return
        with self._lock:
            self._stamps.extend([self._clock()] * extra)


class _Pending:
    """Petición en curso: espera su respuesta final y guarda su último progreso."""

    def __init__(self, state: TransferState | None = None):
        self.state = state
        self._done = threading.Event()
        self._response: dict | None = None
        self._error: SoulseekError | None = None

    def finish(self, response: dict | None = None, error: SoulseekError | None = None) -> None:
        self._response = response
        self._error = error
        self._done.set()

    def finished(self) -> bool:
        return self._done.is_set()

    def wait(self, cancel: threading.Event | None = None) -> None:
        """Espera la respuesta; con `cancel` activo lanza `SoulseekError("cancelled")`."""
        if cancel is None:
            self._done.wait()
            return
        while not self._done.wait(_RESPONSE_POLL_SECONDS):
            if cancel.is_set():
                raise _cancelled_error()

    def outcome(self) -> dict:
        """Respuesta correcta o el error con el que acabó la petición."""
        if self._error is not None:
            raise self._error
        return self._response


class _BridgeProcess:
    """Un proceso del puente: tuberías, hilos lectores y reparto de respuestas."""

    def __init__(
        self,
        command: list[str],
        secret: str,
        on_state: Callable[[str, str], None],
    ):
        self._secret = secret
        self._on_state = on_state
        self._ids = count(1)
        self._pending: dict[int, _Pending] = {}
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._stderr: deque[str] = deque(maxlen=_STDERR_LINES)
        self._death_text: str | None = None
        try:
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=proc.creation_flags(),
            )
        except OSError as exc:
            raise SoulseekError(
                "no_bridge",
                f"No se pudo arrancar el puente de Soulseek «{command[0]}»: {exc}",
            ) from exc
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread.start()
        self._stdout_thread.start()

    def alive(self) -> bool:
        with self._lock:
            return self._death_text is None

    def submit(self, op: str, fields: dict, pending: _Pending) -> int:
        """Envía una petición cuya respuesta recibirá `pending`; devuelve su `id`."""
        with self._lock:
            if self._death_text is not None:
                raise SoulseekError("bridge_died", self._death_text)
            request_id = next(self._ids)
            self._pending[request_id] = pending
        try:
            self._write({"id": request_id, "op": op, **fields})
        except SoulseekError:
            self.forget(request_id)
            raise
        return request_id

    def request(self, op: str, fields: dict, cancel: threading.Event | None = None) -> dict:
        """Envía una petición y espera su respuesta; lanza `SoulseekError` si falla."""
        pending = _Pending()
        request_id = self.submit(op, fields, pending)
        try:
            pending.wait(cancel)
        except SoulseekError:
            # El puente también debe soltarla: una búsqueda viva ocupa cupo.
            self.cancel(request_id)
            self.forget(request_id)
            raise
        return pending.outcome()

    def forget(self, request_id: int) -> None:
        with self._lock:
            self._pending.pop(request_id, None)

    def cancel(self, target: int) -> None:
        """Pide cancelar la petición `target`; su propia respuesta dirá cómo acabó."""
        with contextlib.suppress(SoulseekError):
            # Solo falla con el puente muerto, y entonces el hilo lector ya acaba
            # `target` con `bridge_died`: el fallo llega por su `result()`.
            self._send_without_reply("cancel", {"target": target})

    def stop(self) -> None:
        """Manda `quit`, espera y, si el proceso sigue vivo, lo mata."""
        with contextlib.suppress(SoulseekError):
            # Si no se puede escribir, el proceso ya no atiende: lo resuelve la espera.
            self._send_without_reply("quit", {})
        try:
            self._process.wait(timeout=_CLOSE_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        with contextlib.suppress(OSError):
            # En Windows, cerrar una tubería rota da error aunque ya no quede nada por hacer.
            self._process.stdin.close()

    def _send_without_reply(self, op: str, fields: dict) -> None:
        with self._lock:
            request_id = next(self._ids)
        self._write({"id": request_id, "op": op, **fields})

    def _write(self, message: dict) -> None:
        line = json.dumps(message, ensure_ascii=False) + "\n"
        try:
            with self._write_lock:
                self._process.stdin.write(line)
                self._process.stdin.flush()
        except (OSError, ValueError) as exc:
            self._stderr_thread.join(_STDERR_DRAIN_SECONDS)
            raise SoulseekError("bridge_died", self._compose_death_text()) from exc

    def _read_stdout(self) -> None:
        try:
            with self._process.stdout as stream:
                for line in stream:
                    self._dispatch(line)
        finally:
            self._mark_dead()

    def _read_stderr(self) -> None:
        with self._process.stderr as stream:
            for line in stream:
                self._stderr.append(line.rstrip("\r\n"))

    def _dispatch(self, line: str) -> None:
        """Reparte una línea de stdout a la petición o al evento que le corresponde."""
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            self._stderr.append(f"Línea del puente no válida: {line.rstrip()}")
            return
        if not isinstance(message, dict):
            self._stderr.append(f"Línea del puente no válida: {line.rstrip()}")
        elif message.get("event") == "state":
            self._dispatch_state(message)
        elif message.get("event") == "progress":
            self._dispatch_progress(message)
        elif "event" not in message:
            self._dispatch_response(message)

    def _dispatch_state(self, message: dict) -> None:
        state = message.get("state", "")
        try:
            self._on_state(state, self._scrub(message.get("error", "")))
        except Exception as exc:  # un receptor roto no puede dejar sin lector al puente
            self._stderr.append(f"Fallo al avisar del estado «{state}»: {exc!r}")

    def _dispatch_progress(self, message: dict) -> None:
        with self._lock:
            pending = self._pending.get(message.get("id"))
        if pending is None or pending.state is None:
            return
        previous = pending.state
        pending.state = TransferState(
            phase=message.get("phase", previous.phase),
            bytes=message.get("bytes", previous.bytes),
            total=message.get("total", previous.total),
            speed=message.get("speed", previous.speed),
            place=message.get("place", previous.place),
            wait=message.get("wait", previous.wait),
        )

    def _dispatch_response(self, message: dict) -> None:
        with self._lock:
            pending = self._pending.pop(message.get("id"), None)
        if pending is None:
            if not message.get("ok"):
                self._stderr.append(f"Error del puente sin petición: {self._scrub(str(message))}")
            return
        if message.get("ok"):
            pending.finish(response=message)
            return
        code = message.get("code", _UNKNOWN_CODE)
        pending.finish(error=SoulseekError(code, self._scrub(message.get("error", code))))

    def _mark_dead(self) -> None:
        """Acaba todas las peticiones pendientes con `bridge_died`."""
        self._stderr_thread.join(_STDERR_DRAIN_SECONDS)
        text = self._compose_death_text()
        with self._lock:
            self._death_text = text
            pending = list(self._pending.values())
            self._pending.clear()
        for item in pending:
            item.finish(error=SoulseekError("bridge_died", text))

    def _compose_death_text(self) -> str:
        detail = " | ".join(self._stderr) or "(sin salida de error)"
        return self._scrub(
            "El puente de Soulseek se ha cerrado de repente. "
            f"Últimas líneas de stderr: {detail}"
        )

    def _scrub(self, text: str) -> str:
        """Borra la contraseña de un texto que puede acabar a la vista del usuario."""
        return text.replace(self._secret, _SECRET_MASK) if self._secret else text


class Transfer:
    """Descarga viva."""

    def __init__(self, bridge: _BridgeProcess, request_id: int, pending: _Pending):
        self._bridge = bridge
        self._request_id = request_id
        self._pending = pending

    def state(self) -> TransferState:
        return self._pending.state

    def finished(self) -> bool:
        return self._pending.finished()

    def cancel(self) -> None:
        """Pide cancelar la descarga; no hace nada si ya ha terminado."""
        if not self.finished():
            self._bridge.cancel(self._request_id)

    def result(self) -> Path:
        """Ruta del fichero descargado; lanza `SoulseekError` si la descarga falló."""
        if not self.finished():
            raise RuntimeError("Transfer.result() solo se puede llamar tras finished().")
        return Path(self._pending.outcome()["path"])


class SoulseekClient:
    """Sesión con el puente: la arranca al primer uso y limita las búsquedas."""

    def __init__(
        self,
        settings: SoulseekSettings,
        *,
        command: list[str] | None = None,
        limiter: SearchLimiter | None = None,
        on_state: Callable[[str, str], None] | None = None,
    ):
        self._settings = settings
        self._command = command
        self._limiter = limiter if limiter is not None else SearchLimiter()
        self._on_state = on_state
        self._connect_lock = threading.Lock()
        self._bridge_lock = threading.Lock()
        self._bridge: _BridgeProcess | None = None
        self._failure: SoulseekError | None = None

    def connect(self, cancel: threading.Event | None = None) -> None:
        """Arranca y conecta el puente si hace falta; relanza un fallo ya recordado."""
        self._ensure_bridge(cancel)

    def search(
        self,
        query: str,
        seconds: int,
        *,
        expected: list[dict] | None = None,
        variants: bool = False,
        cancel: threading.Event | None = None,
    ) -> SearchResult:
        """Busca respetando el límite; reintenta si el puente responde `busy`."""
        fields = {
            "query": query,
            "seconds": seconds,
            "variants": variants,
            "quality": self._settings.quality,
        }
        if expected is not None:
            fields["expected"] = expected
        retries_left = _BUSY_RETRIES
        while True:
            try:
                response = self._search_once(fields, cancel)
                break
            except SoulseekError as exc:
                if exc.code != "busy" or retries_left == 0:
                    raise
            retries_left -= 1
            _pause(_BUSY_RETRY_SECONDS, cancel)
        result = SearchResult(
            responses=response["responses"],
            sent=tuple(response["sent"]),
            sources=tuple(response["sources"]),
        )
        self._limiter.charge(len(result.sent) - 1)
        return result

    def start_download(self, user: str, path: str, local: Path, size: int) -> Transfer:
        """Lanza la descarga de `path` hacia `local` y devuelve su `Transfer`."""
        bridge = self._ensure_bridge()
        pending = _Pending(TransferState(_PHASE_QUEUED, 0, size, 0, _UNKNOWN_PLACE, ""))
        fields = {"user": user, "path": path, "local": local.as_posix(), "size": size}
        request_id = bridge.submit("download", fields, pending)
        return Transfer(bridge, request_id, pending)

    def close(self) -> None:
        """Cierra el puente si está abierto; una segunda llamada no hace nada."""
        with self._bridge_lock:
            bridge, self._bridge = self._bridge, None
        if bridge is not None:
            bridge.stop()

    def _ensure_bridge(self, cancel: threading.Event | None = None) -> _BridgeProcess:
        """Puente conectado; lo arranca, o lo sustituye si murió tras conectar."""
        with self._connect_lock:
            if self._failure is not None:
                raise SoulseekError(self._failure.code, str(self._failure))
            current = self._bridge
            if current is not None and current.alive():
                return current
            self.close()
            try:
                return self._open_bridge(cancel)
            except SoulseekError as exc:
                if exc.code != "cancelled":
                    self._failure = exc
                self.close()
                raise

    def _open_bridge(self, cancel: threading.Event | None) -> _BridgeProcess:
        command = self._command if self._command is not None else [str(find_bridge())]
        bridge = _BridgeProcess(command, self._settings.password, self._handle_state)
        with self._bridge_lock:
            self._bridge = bridge
        bridge.request(
            "connect",
            {
                "user": self._settings.user,
                "password": self._settings.password,
                "port": self._settings.port,
                "timeout_s": CONNECT_TIMEOUT_SECONDS,
            },
            cancel,
        )
        return bridge

    def _search_once(self, fields: dict, cancel: threading.Event | None) -> dict:
        bridge = self._ensure_bridge(cancel)
        self._limiter.acquire(cancel)
        return bridge.request("search", fields, cancel)

    def _handle_state(self, state: str, error: str) -> None:
        if state == _STATE_KICKED:
            self._failure = SoulseekError("kicked", _KICKED_TEXT)
        if self._on_state is not None:
            self._on_state(state, error)


def _pause(seconds: float, cancel: threading.Event | None) -> None:
    """Espera `seconds`; con `cancel` activo lanza `SoulseekError("cancelled")`."""
    if cancel is None:
        time.sleep(seconds)
    elif cancel.wait(seconds):
        raise _cancelled_error()


def find_bridge() -> Path:
    """Ruta del puente: junto al exe, en desarrollo en `slskpuente/`, y si no, en el PATH."""
    if getattr(sys, "frozen", False):
        local = Path(sys.executable).resolve().parent / BRIDGE_NAME
    else:
        local = _REPO_ROOT / _DEV_BRIDGE_FOLDER / BRIDGE_NAME
    if local.is_file():
        return local
    on_path = shutil.which(BRIDGE_NAME)
    if on_path is not None:
        return Path(on_path)
    raise SoulseekError(
        "no_bridge",
        f"No se encontró {BRIDGE_NAME}. Compílalo con "
        f"«go -C slskpuente build -o {BRIDGE_NAME} .» y déjalo junto a joseante.exe "
        "o en el PATH.",
    )


def test_account(settings: SoulseekSettings) -> None:
    """Conecta y cierra para comprobar la cuenta; lanza `SoulseekError` si falla."""
    client = SoulseekClient(settings)
    try:
        client.connect()
    finally:
        client.close()
