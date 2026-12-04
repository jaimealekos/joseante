"""Reproducción de audio con ffplay para comparar pistas."""

import collections
import logging
import shutil
import subprocess
import threading
from typing import Callable

from . import proc

log = logging.getLogger(__name__)

RESOLVE_TIMEOUT = 30.0  # segundos para que yt-dlp dé la URL del audio
STOP_TIMEOUT = 2.0  # segundos que se espera al terminar tras terminate()

STATE_LOADING = "loading"
STATE_PLAYING = "playing"
STATE_STOPPED = "stopped"
STATE_ERROR = "error"

_YT_DLP_MISSING = "No se encontró yt-dlp."
_RESOLVE_TIMEOUT_MESSAGE = "No se pudo abrir el audio: tardó demasiado."
_RESOLVE_EMPTY_MESSAGE = "yt-dlp no devolvió ninguna URL"
_FFPLAY_MISSING = "No se encontró ffplay (viene con ffmpeg)."


class Player:
    """Reproduce de uno en uno; no deja escapar excepciones de `play` ni `stop`.

    `on_state` se llama siempre sin el cerrojo cogido, para que quien lo atiende pueda
    tomar el suyo sin invertir el orden con quien llama a `play`, `stop` o `current`
    teniéndolo cogido. Los avisos se encolan con el cerrojo, así que llegan en orden.
    """

    def __init__(
        self,
        *,
        ffplay: str = "ffplay",
        yt_dlp: str = "yt-dlp",
        on_state: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self._ffplay = ffplay
        self._yt_dlp = yt_dlp
        self._on_state = on_state or (lambda _token, _state, _detail: None)
        self._lock = threading.Lock()
        self._events: collections.deque[tuple[str, str, str]] = collections.deque()
        self._delivering = False
        self._generation = 0
        self._token = ""
        self._process = None

    def available(self) -> bool:
        """`True` si `ffplay` está en el PATH."""
        return shutil.which(self._ffplay) is not None

    @property
    def current(self) -> str:
        """Token de lo que suena o carga; `""` si nada."""
        with self._lock:
            return self._token

    def play(self, token: str, url: str, *, direct: bool) -> None:
        """Carga y reproduce `url`, identificándola con `token`."""
        self.stop()
        with self._lock:
            self._generation += 1
            generation = self._generation
            self._token = token
        self._emit(token, STATE_LOADING, "")
        threading.Thread(
            target=self._play,
            args=(generation, token, url, direct),
            daemon=True,
        ).start()

    def stop(self) -> None:
        """Detiene lo que suene; sin nada sonando, no hace nada."""
        with self._lock:
            self._generation += 1
            token = self._token
            process = self._process
            self._token = ""
            self._process = None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill()
        if token:
            self._emit(token, STATE_STOPPED, "")

    def _play(self, generation: int, token: str, url: str, direct: bool) -> None:
        """Hilo: resuelve la URL del audio si hace falta y lanza ffplay."""
        if direct:
            audio = url
        else:
            audio = self._resolve(generation, token, url)
            if audio is None:
                return
        self._launch(generation, token, audio)

    def _resolve(self, generation: int, token: str, url: str) -> str | None:
        """Pide a yt-dlp la URL del audio; ante fallo avisa y devuelve `None`."""
        try:
            result = subprocess.run(
                [
                    self._yt_dlp,
                    "-g",
                    "-f",
                    "ba/b",
                    "--no-playlist",
                    "--no-warnings",
                    url,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=RESOLVE_TIMEOUT,
                creationflags=proc.creation_flags(),
            )
        except subprocess.TimeoutExpired:
            self._fail(generation, token, _RESOLVE_TIMEOUT_MESSAGE)
            return None
        except FileNotFoundError:
            self._fail(generation, token, _YT_DLP_MISSING)
            return None
        except OSError as exc:
            self._fail(generation, token, f"No se pudo abrir el audio: {exc}")
            return None
        audio = next(
            (line.strip() for line in result.stdout.splitlines() if line.strip()), ""
        )
        if result.returncode != 0 or not audio:
            lines = result.stderr.strip().splitlines()
            detail = lines[-1] if lines else _RESOLVE_EMPTY_MESSAGE
            self._fail(generation, token, f"No se pudo abrir el audio: {detail}")
            return None
        return audio

    def _launch(self, generation: int, token: str, audio: str) -> None:
        """Lanza ffplay si la generación sigue vigente y avisa hasta que termina."""
        with self._lock:
            if self._generation != generation:
                return
            error = self._start(audio)
            if error is None:
                process = self._process
                self._events.append((token, STATE_PLAYING, ""))
        if error is not None:
            self._fail(generation, token, error)
            return
        self._deliver_events()
        process.wait()
        with self._lock:
            if self._generation != generation:
                return
            self._token = ""
            self._process = None
            self._events.append((token, STATE_STOPPED, ""))
        self._deliver_events()

    def _start(self, audio: str) -> str | None:
        """Lanza ffplay; deja el proceso en `self._process` o da el error."""
        try:
            process = subprocess.Popen(
                [
                    self._ffplay,
                    "-nodisp",
                    "-autoexit",
                    "-loglevel",
                    "error",
                    "-i",
                    audio,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=proc.creation_flags(),
            )
        except FileNotFoundError:
            return _FFPLAY_MISSING
        except OSError as exc:
            return f"No se pudo reproducir el audio: {exc}"
        self._process = process
        return None

    def _fail(self, generation: int, token: str, detail: str) -> None:
        """Si la generación sigue vigente, suelta el token y emite el error."""
        with self._lock:
            if self._generation != generation:
                return
            self._token = ""
            self._process = None
            self._events.append((token, STATE_ERROR, detail))
        self._deliver_events()

    def _emit(self, token: str, state: str, detail: str) -> None:
        """Encola el cambio de estado y lo entrega."""
        with self._lock:
            self._events.append((token, state, detail))
        self._deliver_events()

    def _deliver_events(self) -> None:
        """Entrega lo encolado sin cerrojo; si otro hilo ya entrega, se lo deja a él."""
        with self._lock:
            if self._delivering:
                return
            self._delivering = True
        while True:
            with self._lock:
                if not self._events:
                    self._delivering = False
                    return
                event = self._events.popleft()
            try:
                self._on_state(*event)
            except Exception:
                log.exception("Falló el aviso de estado del reproductor: %s", event[1])
