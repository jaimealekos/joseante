"""Lógica de la ventana, sin webview ni tkinter.

Opciones y ``config.ini``, enrutado de URL a pestaña, cola de URLs, ciclo de trabajo,
diálogos que bloquean, Probar de Soulseek, reproductor y bitácora. La vista solo recibe
eventos por ``emit`` y llama a los métodos públicos, que devuelven JSON y nunca lanzan.

Todo el estado va protegido por un único cerrojo; ``emit`` se llama con él cogido para
conservar el orden de los eventos, así que no debe bloquear.
"""

import base64
import functools
import logging
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

from . import (
    about,
    album,
    converter,
    cookies,
    encoders,
    errors,
    finder,
    history,
    jobevents,
    music_job,
    pipeline,
    probe,
    protocol,
    release,
    soulseek,
    tools,
    trackmatch,
    updater,
)
from . import player as player_module
from .config import (
    AUDIO_FORMATS,
    DEFAULT_SOURCE_ORDER,
    DEFAULT_SUBTITLE_LANGS,
    MP3_BITRATES,
    SOULSEEK_QUALITIES,
    TABS,
    VIDEO_QUALITIES,
    Config,
    data_dir,
    save_config,
)

log = logging.getLogger(__name__)

TICK_SECONDS = 0.5     # cada cuánto se reenvía el estado con el tiempo transcurrido
JOB_STOP_SECONDS = 10.0  # lo que espera el cierre de ventana al hilo del trabajo cancelado
TOOLS_WAIT_SECONDS = 0.5  # sondeo de la instalación de herramientas al arrancar
LOG_MAX_LINES = 500
LINK_CACHE_MAX = 20  # sondeos distintos que se recuerdan por sesión
SUMMARY_FILES_MAX = 50  # ficheros que caben en la ficha final
SUMMARY_DETAIL_MAX = 300  # caracteres del detalle de un fallo
HISTORY_VIEW_MAX = history.VIEW_MAX  # entradas que devuelve Api.history
BYTES_PER_MB = 1_000_000
TIME_FORMAT = "%H:%M:%S"
PASSWORD_MASK = "•••"
PASSWORD_MASK_MIN_LENGTH = 3  # más corta, enmascararla destrozaría cualquier texto
BROWSER_SCHEMES = frozenset({"http", "https"})
LOG_SOURCE_APP = "joseante"
LOG_SOURCE_SOULSEEK = "soulseek"

LEVEL_INFO = "info"
LEVEL_OK = "ok"
LEVEL_WARN = "warn"
LEVEL_ERROR = "error"

STATE_IDLE = "idle"
STATE_RUNNING = "running"
STATE_FINISHED = "finished"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"

# Nombres que entiende taskbar.TaskbarProgress para cada estado de la vista.
TASKBAR_RUNNING = "running"
TASKBAR_DONE = "done"
TASKBAR_WARNING = "warning"
TASKBAR_ERROR = "error"
TASKBAR_CANCELLED = "cancelled"

KIND_MUSIC = "music"
KIND_VIDEO = "video"

TAB_VIDEO = "video"
TAB_AUDIO = "audio"
TAB_LABELS = {TAB_VIDEO: "Vídeo", TAB_AUDIO: "Audio"}

FIELD_URL = "url"
FIELD_OUTPUT_DIR = "output_dir"
FIELD_TRIM_FROM = "trim_from"
FIELD_TRIM_TO = "trim_to"

SERVICE_LABELS = {
    release.SERVICE_YOUTUBE: "YouTube",
    release.SERVICE_SPOTIFY: "Spotify",
    release.SERVICE_BANDCAMP: "Bandcamp",
    release.SERVICE_SOUNDCLOUD: "SoundCloud",
    release.SERVICE_YTMUSIC_ALBUM: "YouTube Music",
}
SCOPES = frozenset({"one", "all", "album", ""})
TRIM_PATTERN = re.compile(r"^(?:\d+:[0-5]\d|\d+:[0-5]\d:[0-5]\d)$")
TRIM_FORMAT_MESSAGE = "El recorte debe tener el formato m:ss o h:mm:ss."
BAD_SCOPE_MESSAGE = "Alcance desconocido."
ANALYZING_MESSAGE = "Analizando enlace…"
PROBE_FAILED_MESSAGE = "No se pudo analizar el enlace: {error}"

BITRATE_LABELS = {
    "max": "Máximo",
    "320": "320 kbps",
    "256": "256 kbps",
    "192": "192 kbps",
    "160": "160 kbps",
    "128": "128 kbps",
}
QUALITY_LABELS = {
    soulseek.QUALITY_FLAC_ONLY: "Solo FLAC",
    soulseek.QUALITY_FLAC_PREFERRED: "FLAC preferido",
    soulseek.QUALITY_ANY: "Cualquiera (FLAC o MP3)",
}

STAGE_LABELS_VIDEO = {
    "download": "bajando vídeo",
    "convert": "convirtiendo a H.264",
    "mp3": "convirtiendo a MP3",
}
STAGE_LABELS_AUDIO = {
    "search": "buscando pistas",
    "download": "bajando audio",
    "convert": "convirtiendo a MP3",
    "mp3": "convirtiendo a MP3",
    "tag": "etiquetando",
}
STAGE_LABEL_OTHER = "trabajando"

OPEN_MESSAGE = "Pega un enlace y pulsa Descargar."
EMPTY_URL_MESSAGE = "Pega un enlace antes de descargar."
BAD_URL_MESSAGE = "El enlace no parece válido; revísalo."
NO_OUTPUT_DIR_MESSAGE = "Elige una carpeta destino."
CLIPBOARD_EMPTY_MESSAGE = "El portapapeles no tiene un enlace."
CANCELLED_MESSAGE = "Cancelado. Pulsa Descargar para volver a empezar."
CLOSING_MESSAGE = "La ventana se está cerrando."
BAD_ANSWER_MESSAGE = "La respuesta del diálogo no es válida."
DIALOG_CLOSED_MESSAGE = "Ese diálogo ya está cerrado."
DIALOG_BUSY_MESSAGE = "Espera a que termine la comprobación en curso."
WAITING_TOOLS_MESSAGE = (
    "Esperando a que terminen de instalarse las herramientas "
    "(yt-dlp, ffmpeg, deno)…"
)
DIALOG_WELCOME = "welcome"
TOOLS_INSTALLING = "installing"
TOOLS_READY = "ready"
TOOLS_ERROR = "error"
TOOLS_INITIAL_TEXT = "instalando…"
TOOLS_READY_TEXT = "yt-dlp, ffmpeg y deno listos."
WELCOME_INSTRUCTIONS = (
    "Crea un marcador nuevo en la barra de marcadores y pega esto como dirección. "
    "Púlsalo en cualquier vídeo para mandarlo a joseante."
)
WELCOME_SESSION_NOTE = (
    "Para vídeos privados, con edad o de cuentas que exigen entrar."
)
ENCODER_MISSING = (
    "! sin codificador por hardware: los vídeos se bajarán ya en H.264"
)
ENCODER_PENDING = "se comprobará cuando terminen las herramientas"

HISTORY_BAD_LINES = "El historial tenía {count} líneas ilegibles; se han saltado."
HISTORY_READ_FAILED = "No se pudo leer el historial: {error}."
HISTORY_WRITE_FAILED = "No se pudo guardar en el historial: {error}."
HISTORY_MISSING = "Ya no está en «{folder}»."
HISTORY_BAD_INDEX = "Ese historial no está."
RERUN_NONE_MESSAGE = "No hay ningún trabajo fallido que reintentar."
UPDATE_BUSY_MESSAGE = "Ya se está actualizando."
UPDATE_FAILED_MESSAGE = "No se pudieron actualizar las herramientas."
UPDATE_NOTHING_TO_RETRY = "No hay ningún trabajo fallido que reintentar."
NOTIFY_TITLE = "joseante"
NOTIFY_CHECK_FAILED = "No se pudo comprobar si la ventana tiene el foco: {error}."
NOTIFY_FAILED = "No se pudo mostrar el aviso de Windows: {error}."

SOURCES_NOTICE_MANY = "Con una sola marcada, se baja solo de ahí."
SOURCES_NOTICE_ONE = "! Es la única marcada: no se puede desmarcar."
SOURCES_BAD_ORDER = "El orden debe llevar cada fuente una sola vez."
SOURCES_BAD_OFF = "Hay una fuente desmarcada que no existe."
SOURCES_ALL_OFF = "Tiene que quedar una fuente marcada."
SOULSEEK_NO_ACCOUNT = "! Soulseek marcado sin cuenta: se saltará."
SOULSEEK_SKIPPED_MESSAGE = "Soulseek no tiene cuenta: se salta."
VIDEO_TITLE_MESSAGE = "Bajando: {title}"
NO_ENCODER_NOTICE = (
    "Este equipo no tiene codificador H.264 por hardware: se pedirá a la web el "
    "vídeo ya en H.264 y solo se cambiará de contenedor."
)

PROBE_IDLE = "Sin probar"
PROBE_RUNNING = "Probando…"
PROBE_BLOCKS_START = (
    "Espera a que termine la prueba de la cuenta de Soulseek y vuelve a pulsar Descargar."
)
PROBE_BLOCKED_BY_JOB = "Probar no está disponible con un trabajo en marcha."
PROBE_NO_ACCOUNT = "Escribe el usuario y la contraseña de Soulseek."
PROBE_ALREADY_RUNNING = "Ya hay una prueba de la cuenta en marcha."
PROBE_STATE_IDLE = "idle"
PROBE_STATE_BUSY = "busy"
PROBE_STATE_OK = "ok"
PROBE_STATE_ERROR = "error"

ARTIST_LABEL_MAX = 60
ARTIST_OPEN_MESSAGE = "Las pistas tienen artistas distintos: elige el artista del álbum."
ARTIST_INTRO = (
    "Las pistas de este álbum tienen artistas distintos.\n"
    "Elige el que se usará en la carpeta y en todas las pistas."
)
ARTIST_HELP_MESSAGE = "Cancelar detiene el trabajo y no guarda ninguna pista."
ARTIST_ERROR_MESSAGE = "Escribe el nombre del artista o elige uno de la lista."

ALBUM_OPEN_MESSAGE = "Confirma los datos del álbum."
ALBUM_WARNING_MESSAGE = "Las pistas tienen artistas distintos;\nse usará este en todas."
ALBUM_ERROR_ARTIST = "Escribe el nombre del artista."
ALBUM_ERROR_NAME = "Escribe el nombre del álbum."
ALBUM_ERROR_YEAR = "El año debe tener 4 cifras o quedar vacío."
YEAR_DIGITS = 4

PLAYLIST_OPEN_MESSAGE = "Confirma los datos de la playlist."
PLAYLIST_NAME_HINT = "Va en la carpeta y en la etiqueta Álbum."
PLAYLIST_FLAC_NOTE = "Se añade [FLAC] si todas las pistas son FLAC."
PLAYLIST_ERROR_NAME = "Escribe el nombre de la playlist."
PLAYLIST_ERROR_ARTIST = "Escribe el artista del álbum."
PLAYLIST_CHOOSE_LABEL = "Elegir imagen…"
PLAYLIST_CHOOSE_LOADING = "Cargando…"
PLAYLIST_NOT_OPEN = "No hay ningún diálogo de playlist abierto con ese número."
PLAYLIST_PREVIEW_FILE = "caratula.png"

REVIEW_REASON_LABELS = {
    music_job.REVIEW_DOUBT: "dudosa",
    music_job.REVIEW_MISSING: "no encontrada",
    music_job.REVIEW_FAILED: "no se pudo bajar",
}
REVIEW_EXPLANATION = (
    "Escucha la original y la opción elegida; cambia de opción, pega otro "
    "enlace o salta la pista."
)
REVIEW_EXPLANATION_NO_FFPLAY = (
    "Sin ffplay no se puede escuchar aquí: «Abrir página» abre la opción "
    "elegida en el navegador."
)
REVIEW_NO_MATCHES = "Sin candidatos."
REVIEW_HINT_WITH_MATCHES = "Pega otro enlace (YouTube, SoundCloud, Bandcamp…)"
REVIEW_HINT_WITHOUT_MATCHES = "Pega un enlace (YouTube, SoundCloud, Bandcamp…)"
REVIEW_NO_CHOICE = "Pega un enlace o marca «Saltar»."
REVIEW_CHECKING = "Comprobando enlaces…"
REVIEW_BUTTON_ORIGINAL = "▶ Original"
REVIEW_BUTTON_LISTEN = "▶ Escuchar"
REVIEW_BUTTON_LOADING = "Cargando…"
REVIEW_BUTTON_STOP = "■ Parar"
REVIEW_BUTTON_NO_PREVIEW = "Sin muestra"
REVIEW_BUTTON_BROWSER = "Abrir página"
REVIEW_BUTTON_NO_LISTEN = "Sin escucha"
REVIEW_SOULSEEK_NOTE = "Soulseek no se puede escuchar sin bajar. Archivo: {title}"
REVIEW_SKIPPED_REASON = "la saltaste en la revisión"
FAILED_NO_REASON = "sin motivo conocido"
UNKNOWN_TRACK_TITLE = "(pista sin datos)"
PLAY_NO_REVIEW = "No hay ninguna revisión abierta."
PLAY_NOT_AVAILABLE = "Esa opción no se puede escuchar."
PLAY_KIND_ORIGINAL = "original"
PLAY_KIND_CHOICE = "choice"
PLAY_KIND_LINK = "link"
OPEN_SOURCE_NO_TRACK = "Esa pista no está en la tabla."
OPEN_SOURCE_NO_URL = "Esa pista no tiene una página que abrir."
OPEN_SOURCE_NO_BROWSER = "No se pudo abrir el navegador."
OPEN_TRACK_NO_TRACK = "Esa pista no está en la tabla."
OPEN_TRACK_NOT_DONE = "Esa pista no está terminada."
OPEN_TRACK_NO_PATH = "Esa pista no tiene un fichero que abrir."
OPEN_TRACK_MISSING = "El fichero ya no está: {path}."
OPEN_TRACK_FILE_FAILED = "No se pudo abrir el fichero: {error}."
OPEN_TRACK_FOLDER_FAILED = "No se pudo abrir la carpeta: {error}."

QUEUE_WAIT_LABEL = "Esperar en Soulseek"
QUEUE_ALTERNATIVE_LABEL = "Usar alternativa"
QUEUE_NO_ANSWER = "Sin respuesta en {seconds} s: se usa la alternativa."

_COVER_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
_DEFAULT_COVER_MIME = "image/png"
_BOOL_OPTIONS = frozenset(
    {
        "subtitles",
        "close_when_done",
        "play_sound_when_done",
        "notify_when_done",
    }
)
_BITRATE_OPTIONS = frozenset({"mp3_bitrate"})
_TRIM_OPTIONS = frozenset({FIELD_TRIM_FROM, FIELD_TRIM_TO})
_KEPT_BYTES_PHASES = frozenset(
    {jobevents.PHASE_CONVERTING, jobevents.PHASE_TAGGING, jobevents.PHASE_DONE}
)
_MISSING_PHASES = frozenset({jobevents.PHASE_FAILED, jobevents.PHASE_SKIPPED})
# Filas que una cancelación deja como están; las demás pasan a PHASE_CANCELLED.
_SETTLED_PHASES = _MISSING_PHASES | {jobevents.PHASE_DONE, jobevents.PHASE_CANCELLED}


class NativeDialogs(Protocol):
    """Diálogos del sistema, portapapeles y sesiones; `webui` los implementa."""

    def folder(self) -> str | None: ...

    def image(self) -> str | None: ...

    def clipboard_get(self) -> str: ...

    def clipboard_set(self, text: str) -> None: ...

    def cookies(self, urls: list[str]) -> list[cookies.CookieRecord]: ...

    def login(self, site_url: str, title: str, on_closed: Callable[[], None]) -> None: ...

    def logout(self, urls: list[str]) -> None: ...


# --- Textos puros -----------------------------------------------------------------


def _count_word(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _format_clock(seconds: float) -> str:
    """``m:ss`` (o ``h:mm:ss`` desde una hora), sin cero a la izquierda."""
    hours, remainder = divmod(max(0, int(seconds)), 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _signed_time(duration: float, track_duration: float) -> str:
    """Tiempo del candidato con la diferencia firmada respecto a la pista."""
    if duration <= 0:
        return "duración desconocida"
    clock = _format_clock(duration)
    if track_duration <= 0:
        return clock
    diff = round(duration - track_duration)
    if diff == 0:
        return f"{clock} (±0 s)"
    sign = "+" if diff > 0 else "−"
    return f"{clock} ({sign}{abs(diff)} s)"


def _absolute_time(duration: float, duration_diff: float) -> str:
    """Tiempo del candidato con su diferencia absoluta, si se conoce."""
    if duration <= 0:
        return "duración desconocida"
    if math.isfinite(duration_diff):
        return f"{_format_clock(duration)} (±{round(duration_diff)} s)"
    return _format_clock(duration)


def _soulseek_format(candidate: trackmatch.Candidate) -> str:
    """Formato de un archivo de Soulseek: ``FLAC``, ``MP3 320``…"""
    kind = candidate.ext.lstrip(".").upper()
    if kind == "MP3" and candidate.bitrate > 0:
        return f"MP3 {candidate.bitrate}"
    return kind


def _candidate_label(candidate: trackmatch.Candidate, track_duration: float) -> str:
    """Etiqueta de un candidato en la revisión."""
    source = trackmatch.SOURCE_LABELS[candidate.source]
    clock = _signed_time(candidate.duration, track_duration)
    if candidate.source == trackmatch.SOURCE_SOULSEEK:
        return f"{source} · {_soulseek_format(candidate)} · {clock} · {candidate.user}"
    dash = " — " if candidate.artist else ""
    return f"{source} · {candidate.title}{dash}{candidate.artist} · {clock}"


def _artist_option(name: str, count: int) -> dict[str, Any]:
    """Candidato a artista: nombre completo y etiqueta recortada con su recuento."""
    shown = name
    if len(shown) > ARTIST_LABEL_MAX:
        shown = shown[: ARTIST_LABEL_MAX - 1] + "…"
    return {
        "name": name,
        "count": count,
        "label": f"{shown}  ({_count_word(count, 'pista', 'pistas')})",
    }


def _folder_name(artist: str, name: str, year: str) -> str:
    """Nombre real de la carpeta, con la misma función que la creará."""
    return album.album_folder_name(album.TrackTags(artist, "", name, year, 0, 0))


def _year_is_valid(year: str) -> bool:
    return not year or (year.isdigit() and len(year) == YEAR_DIGITS)


def _year_suffix(year: str) -> str:
    return f" ({year})" if year else ""


def _text_fields(value: object, names: tuple[str, ...]) -> dict[str, str] | None:
    """Campos de texto recortados de una respuesta; ``None`` si no tiene esa forma."""
    if not isinstance(value, dict):
        return None
    fields = {name: value.get(name) for name in names}
    if not all(isinstance(text, str) for text in fields.values()):
        return None
    return {name: text.strip() for name, text in fields.items()}


def _data_uri(path: Path) -> str:
    """Bytes de una imagen como ``data:`` URI; la página nunca recibe rutas."""
    mime = _COVER_MIME_TYPES.get(path.suffix.lower(), _DEFAULT_COVER_MIME)
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _files_summary(paths: list[Path]) -> str:
    """Formato del resultado: ``1 FLAC, 1 MP3, 3,0 MB``; lo ilegible no suma."""
    counts: dict[str, int] = {}
    size = 0
    for path in paths:
        kind = path.suffix.lstrip(".").upper()
        counts[kind] = counts.get(kind, 0) + 1
        try:
            size += path.stat().st_size
        except OSError:
            continue
    parts = [f"{count} {kind}" for kind, count in counts.items()]
    parts.append(f"{size / BYTES_PER_MB:.1f} MB".replace(".", ","))
    return ", ".join(parts)


def _is_browser_url(url: str) -> bool:
    """`True` solo con http o https: otro esquema podría abrir ficheros o programas."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() in BROWSER_SCHEMES and bool(parts.netloc)


def _final_message(paths: list[Path], music: bool, missing: int) -> str:
    """Línea final de la bitácora, con la carpeta y lo que falte."""
    if not paths:
        text = "No se guardó ningún fichero."
    elif len(paths) == 1:
        text = f"Guardado en {paths[0]}."
    elif music:
        text = f"{len(paths)} pistas guardadas en {paths[0].parent}."
    else:
        text = f"{len(paths)} elementos guardados en {paths[0].parent}."
    return f"{text} Faltan {missing}." if missing else text


def _last_detail(message: str) -> str:
    """Última línea no vacía del error, recortada para la ficha de la vista."""
    lines = [line.strip() for line in message.splitlines() if line.strip()]
    return lines[-1][:SUMMARY_DETAIL_MAX] if lines else ""


# --- Estado de un trabajo y de un diálogo -----------------------------------------


@dataclass(eq=False)
class _Job:
    """Trabajo en marcha; los callbacks de uno ya terminado se ignoran."""

    service: str
    url: str
    kind: str
    mp3: bool
    request: pipeline.JobRequest | music_job.MusicRequest
    title: str
    total: int = 0
    titled: bool = False
    scope: str = ""
    section_from: str = ""
    section_to: str = ""
    cancel: threading.Event = field(default_factory=threading.Event)
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    @property
    def password(self) -> str:
        settings = getattr(self.request, "soulseek", None)
        return settings.password if settings is not None else ""


def _history_kind(job: _Job) -> str:
    """Tipo de la entrada: música, audio (pestaña Audio) o vídeo."""
    if job.kind == KIND_MUSIC:
        return "music"
    return "audio" if job.mp3 else "video"


@dataclass(eq=False)
class _Dialog:
    """Diálogo abierto: el hilo que lo pidió espera en `event`."""

    id: int
    kind: str
    job: _Job
    data: dict[str, Any]
    cancel_value: Any
    on_answer: Callable[["_Dialog", Any], dict[str, Any]]
    subject: Any = None     # lo que se pregunta: propuesta, pistas…
    cover: Path | None = None
    busy: bool = False      # cargando imagen o comprobando enlaces
    closed: bool = False
    value: Any = None
    event: threading.Event = field(default_factory=threading.Event)


class _BadAnswer(Exception):
    """La vista envió una respuesta con una forma que no corresponde."""


def _guarded(method: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Convierte un fallo en ``{"error": texto}``; nunca sale la contraseña."""

    @functools.wraps(method)
    def wrapper(self: "Controller", *args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return self._mask(method(self, *args, **kwargs))
        except Exception as exc:  # frontera con la vista: no debe lanzar nunca
            return self._mask({"error": f"{type(exc).__name__}: {exc}"})

    return wrapper


OK: dict[str, Any] = {"ok": True}


class Controller:
    """Estado de la ventana y puente entre la vista y los trabajos."""

    def __init__(
        self,
        config: Config,
        config_path: Path,
        emit: Callable[[dict], None],
        dialogs: NativeDialogs,
        taskbar: Any,
        player: Any,
        clock: Callable[[], float] = time.monotonic,
        tools_ready: threading.Event | None = None,
    ) -> None:
        self._config = config
        self._config_path = config_path
        self._emit_raw = emit
        self._native = dialogs
        self._taskbar = taskbar
        self._player = player
        self._clock = clock
        self._tools_ready = tools_ready
        self._lock = threading.RLock()
        self._closing = False

        self._state = STATE_IDLE
        self._tab = config.tab
        self._urls = {tab: "" for tab in TABS}
        self._output_text = str(config.output_dir)
        self._pending: list[tuple[str, str, str, str]] = []
        self._field_errors: set[str] = set()
        self._trim = {FIELD_TRIM_FROM: "", FIELD_TRIM_TO: ""}
        self._links: dict[str, probe.LinkInfo] = {}
        self._failed_pending: tuple[str, str, str, str, str, str] | None = None
        self._login_window_open = False
        self._inspect_id = 0
        self._inspect_cancel = threading.Event()
        self._history: list[history.Entry] = []
        self._updating_tools = False

        self._job: _Job | None = None
        self._retry_job: _Job | None = None
        self._last_music: dict[str, Any] | None = None
        self._retries: list[music_job.MusicRetry] = []
        self._retry_thread: threading.Thread | None = None
        self._started_at = 0.0
        self._final_elapsed = 0.0
        self._job_info: dict[str, Any] | None = None
        self._tracks: dict[int, dict[str, Any]] = {}
        self._counted_bytes: dict[int, int] = {}
        self._track_totals: dict[int, int] = {}
        self._source_states: dict[str, dict[str, Any]] = {}
        self._progress: dict[str, Any] | None = None
        self._summary: dict[str, Any] | None = None
        self._summary_paths: list[Path] = []

        self._dialogs: list[_Dialog] = []
        self._next_dialog_id = 1

        self._log_lines: list[dict[str, Any]] = []
        self._next_log_id = 1

        # Se incrementa en cada prueba y en cada cambio: un resultado viejo se tira.
        self._probe_id = 0
        self._probing = False
        self._probe_state = PROBE_STATE_IDLE
        self._probe_text = PROBE_IDLE
        self._encoder_noticed = False
        self._tools_status: dict[str, dict[str, str]] = {
            tool.key: {"state": TOOLS_INSTALLING, "text": ""}
            for tool in tools.TOOLS
        }
        self._tools_state: dict[str, Any] = {
            "state": TOOLS_INSTALLING,
            "text": TOOLS_INITIAL_TEXT,
            "items": self._tools_items(),
        }

        self._log(OPEN_MESSAGE, LEVEL_INFO)
        if config.load_notice:
            self._log(config.load_notice, LEVEL_WARN)
        self._load_history()
        self._emit_state()
        if not config.first_run_done:
            self._open_welcome()

    # --- Historial ----------------------------------------------------------------

    def _history_path(self) -> Path:
        """Fichero del historial en la carpeta de datos."""
        return data_dir() / history.HISTORY_FILE_NAME

    def _load_history(self) -> None:
        """Carga el historial al arrancar; un fichero roto no impide abrir."""
        try:
            entries, bad = history.load(self._history_path())
        except OSError as exc:
            self._log(HISTORY_READ_FAILED.format(error=exc), LEVEL_WARN)
            return
        self._history = list(entries)
        if bad:
            self._log(HISTORY_BAD_LINES.format(count=bad), LEVEL_WARN)

    def _record_history(self, job: _Job, paths: list[Path]) -> None:
        """Añade la entrada del trabajo terminado; un fallo de disco solo avisa."""
        if not paths:
            return
        entry = history.Entry(
            date=time.strftime("%Y-%m-%dT%H:%M"),
            url=job.url,
            key=history.url_key(job.url),
            title=job.title or paths[0].name,
            kind=_history_kind(job),
            paths=tuple(str(path) for path in paths),
            folder=str(paths[0].parent),
        )
        self._history.insert(0, entry)
        del self._history[history.MAX_ENTRIES:]
        try:
            history.add(self._history_path(), entry)
        except OSError as exc:
            self._log(HISTORY_WRITE_FAILED.format(error=exc), LEVEL_WARN)

    def _emit_seen_for_field(self) -> None:
        """Repinta la línea del enlace visible si su entrada del historial cambió."""
        url = self._urls[self._tab].strip()
        if not url:
            return
        seen = self._seen_payload(url)
        if seen is None:
            return
        info = self._links.get(url)
        if info is None:
            self._emit(self._link_event(url, seen=seen))
        else:
            self._emit(
                self._link_event(url, seen=seen, **self._link_fields(info))
            )

    def _seen_payload(self, url: str) -> dict[str, Any] | None:
        """Posición e identidad de la entrada que ya bajó este enlace, si la hay."""
        entry = history.find(self._history, url)
        if entry is None:
            return None
        for index, item in enumerate(self._history):
            if item is entry:
                if index >= HISTORY_VIEW_MAX:
                    return None
                return {
                    "index": index,
                    "date": entry.date,
                    "title": entry.title,
                }
        return None

    def _history_payload(self) -> list[dict[str, Any]]:
        """Entradas para la vista: las 200 más nuevas, con si queda algún fichero."""
        payload = []
        for index, entry in enumerate(self._history[:HISTORY_VIEW_MAX]):
            payload.append(
                {
                    "index": index,
                    "date": entry.date,
                    "title": entry.title,
                    "url": entry.url,
                    "kind": entry.kind,
                    "folder": entry.folder,
                    "count": len(entry.paths),
                    "exists": any(Path(path).is_file() for path in entry.paths),
                }
            )
        return payload

    # --- Eventos y contraseña -----------------------------------------------------

    def _secrets(self) -> list[str]:
        """Contraseñas a ocultar: la guardada y la del trabajo en marcha."""
        found = {self._config.soulseek_password}
        if self._job is not None:
            found.add(self._job.password)
        maskable = (s for s in found if len(s.strip()) >= PASSWORD_MASK_MIN_LENGTH)
        return sorted(maskable, key=len, reverse=True)

    def _mask(self, value: Any) -> Any:
        """Copia de `value` con cualquier contraseña sustituida por la máscara."""
        return self._mask_with(value, self._secrets())

    def _mask_with(self, value: Any, secrets: list[str]) -> Any:
        if isinstance(value, str):
            for secret in secrets:
                value = value.replace(secret, PASSWORD_MASK)
            return value
        if isinstance(value, dict):
            return {key: self._mask_with(item, secrets) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._mask_with(item, secrets) for item in value]
        return value

    def _emit(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._emit_raw(self._mask(event))

    def _emit_state(self) -> None:
        self._emit({"type": "state", **self._state_payload()})

    def _state_payload(self) -> dict[str, Any]:
        return {
            "state": self._state,
            "tab": self._tab,
            "queue": [
                {
                    "service": release.detect_service(url),
                    "label": SERVICE_LABELS.get(
                        release.detect_service(url),
                        release.detect_service(url),
                    ),
                    "url": url,
                }
                for url, _scope, _from, _to in self._pending
            ],
            "elapsed": self._elapsed(),
        }

    def _elapsed(self) -> float:
        if self._job is not None:
            return self._clock() - self._started_at
        return self._final_elapsed

    def _emit_option(self, key: str, value: object) -> None:
        self._emit({"type": "option", "key": key, "value": value})

    # --- Bitácora -----------------------------------------------------------------

    def log_tools(self, text: str, level: str) -> None:
        """Línea de herramientas: a la bitácora y al estado de la bienvenida."""
        self._log(text, level)
        if level in (LEVEL_ERROR, LEVEL_WARN):
            state = TOOLS_ERROR
        elif level == LEVEL_OK:
            state = TOOLS_READY
        else:
            state = TOOLS_INSTALLING
        key = next(
            (tool.key for tool in tools.TOOLS if tool.key.lower() in text.lower()),
            "",
        )
        with self._lock:
            if key:
                self._tools_status[key] = {"state": state, "text": text}
            failed = [
                (name, item["text"])
                for name, item in self._tools_status.items()
                if item["state"] == TOOLS_ERROR
            ]
            if failed:
                text = "\n".join(
                    self._failure_line(name, message) for name, message in failed
                )
                self._set_tools_state(TOOLS_ERROR, text)
            else:
                self._set_tools_state(TOOLS_INSTALLING, text)

    def _tools_items(self) -> list[dict[str, str]]:
        """Estado de cada herramienta para la vista."""
        return [
            {"key": key, **value} for key, value in self._tools_status.items()
        ]

    @staticmethod
    def _failure_line(key: str, message: str) -> str:
        """Resume un error de herramientas como «✗ clave: error»."""
        marker = f"{key}: "
        detail = message.split(marker, 1)[1] if marker in message else message
        detail = detail.split(". Se reintentará", 1)[0].strip()
        return f"✗ {key}: {detail}"

    def _set_tools_state(self, state: str, text: str) -> None:
        """Publica el estado agregado y lo lleva a la bienvenida abierta."""
        self._tools_state = {
            "state": state,
            "text": text,
            "items": self._tools_items(),
        }
        with self._lock:
            self._emit({"type": "tools", **self._tools_state})
            welcome = next(
                (d for d in self._dialogs if d.kind == DIALOG_WELCOME), None
            )
            if welcome is not None:
                self._update_dialog(welcome, {"tools": self._tools_state})

    @_guarded
    def tools_finished(self, ok: bool, failures: tuple[tuple[str, str], ...] = ()) -> dict[str, Any]:
        """Fija el resumen final con el resultado de `tools.ensure_tools`."""
        failed = {key: error for key, error in failures}
        with self._lock:
            for key, item in self._tools_status.items():
                if key in failed:
                    self._tools_status[key] = {
                        "state": TOOLS_ERROR,
                        "text": failed[key],
                    }
                else:
                    self._tools_status[key] = {"state": TOOLS_READY, "text": ""}
            if ok and not failures:
                self._set_tools_state(TOOLS_READY, TOOLS_READY_TEXT)
            else:
                lines = [
                    f"✗ {key}: {error}" for key, error in failures
                ] or ["✗ no se pudieron instalar las herramientas"]
                self._set_tools_state(TOOLS_ERROR, "\n".join(lines))
        return OK

    def _log(self, text: str, level: str, source: str = LOG_SOURCE_APP) -> None:
        """Añade una línea; el mismo mensaje seguido sube `repeat` de la última."""
        with self._lock:
            text = self._mask(text)
            stamp = time.strftime(TIME_FORMAT)
            last = self._log_lines[-1] if self._log_lines else None
            if last is not None and (last["text"], last["level"], last["source"]) == (
                text,
                level,
                source,
            ):
                last["repeat"] += 1
                last["time"] = stamp
                line = last
            else:
                line = {
                    "id": self._next_log_id,
                    "time": stamp,
                    "source": source,
                    "level": level,
                    "text": text,
                    "repeat": 1,
                }
                self._next_log_id += 1
                self._log_lines.append(line)
                del self._log_lines[:-LOG_MAX_LINES]
            self._emit({"type": "log", **line})

    @_guarded
    def copy_log(self) -> dict[str, Any]:
        """Copia la bitácora como texto plano, ya sin contraseñas."""
        with self._lock:
            lines = [
                f"[{line['time']}] {line['text']}"
                + (f" ×{line['repeat']}" if line["repeat"] > 1 else "")
                for line in self._log_lines
            ]
        self._native.clipboard_set("\n".join(lines))
        return OK

    # --- Instantánea --------------------------------------------------------------

    def ready(self) -> dict[str, Any]:
        """Todo lo que la vista necesita para pintarse, también a mitad de trabajo."""
        with self._lock:
            snapshot = self._mask(
                {
                    "state": self._state_payload(),
                    "urls": self._urls,
                    "job": self._job_info,
                    "tracks": [self._tracks[i] for i in sorted(self._tracks)],
                    "source_states": list(self._source_states.values()),
                    "progress": self._progress,
                    "summary": self._summary,
                    "dialogs": [
                        {"id": d.id, "kind": d.kind, "data": d.data}
                        for d in self._dialogs
                    ],
                    "log": self._log_lines,
                    "log_limit": LOG_MAX_LINES,
                    "sources": self._sources_payload(),
                    "soulseek_test": self._probe_payload(),
                    "about": {
                        "name": about.NAME,
                        "version": about.VERSION,
                        "synopsis": about.SINOPSIS_PROGRAMA,
                        "text": about.DESARROLLO_PROGRAMA,
                        "url": about.REPOSITORY_URL,
                    },
                    "choices": {
                        "bitrates": [
                            {"value": value, "label": BITRATE_LABELS[value]}
                            for value in MP3_BITRATES
                        ],
                        "qualities": [
                            {"value": value, "label": QUALITY_LABELS[value]}
                            for value in SOULSEEK_QUALITIES
                        ],
                    },
                }
            )
            # Único sitio donde viaja la contraseña: el campo de la propia cuenta.
            snapshot["options"] = self._options_payload()
        # Las cookies se leen fuera del cerrojo: cerrar la ventana no debe esperarlo.
        snapshot["sessions"] = self._sessions_payload()
        return snapshot

    def _options_payload(self) -> dict[str, Any]:
        config = self._config
        return {
            "output_dir": self._output_text,
            "tab": config.tab,
            "video_quality": config.video_quality,
            "subtitles": config.subtitles,
            "subtitle_langs": config.subtitle_langs,
            "audio_format": config.audio_format,
            "mp3_bitrate": config.mp3_bitrate,
            "trim_from": self._trim[FIELD_TRIM_FROM],
            "trim_to": self._trim[FIELD_TRIM_TO],
            "close_when_done": config.close_when_done,
            "play_sound_when_done": config.play_sound_when_done,
            "notify_when_done": config.notify_when_done,
            "soulseek_user": config.soulseek_user,
            "soulseek_password": config.soulseek_password,
            "soulseek_quality": config.soulseek_quality,
            "log_lines": config.log_lines,
        }

    # --- Sesiones -----------------------------------------------------------------

    @staticmethod
    def _site(site_key: object) -> cookies.Site | None:
        """Sitio conocido por su clave; `None` si no existe."""
        if not isinstance(site_key, str):
            return None
        return next((site for site in cookies.SITES if site.key == site_key), None)

    def _site_active(self, site: cookies.Site) -> bool:
        """¿Hay alguna cookie de sesión del sitio en el perfil de joseante?"""
        try:
            records = self._native.cookies(list(site.cookie_urls))
        except Exception as exc:
            self._log(f"No se pudo leer la sesión de {site.label}: {exc}", LEVEL_WARN)
            return False
        names = {record.name for record in records}
        return any(name in names for name in site.session_cookies)

    def _sessions_payload(self) -> list[dict[str, Any]]:
        """Estado de cada sitio con inicio de sesión conocido."""
        return [
            {"key": site.key, "label": site.label, "active": self._site_active(site)}
            for site in cookies.SITES
        ]

    @_guarded
    def login(self, site_key: object) -> dict[str, Any]:
        """Abre la ventana de inicio de sesión y anota el resultado al cerrarla."""
        site = self._site(site_key)
        if site is None:
            return {"error": f"No hay inicio de sesión para {site_key!r}."}
        with self._lock:
            if self._login_window_open:
                self._log(
                    f"Ya hay una ventana de inicio de sesión abierta ({site.label}).",
                    LEVEL_WARN,
                )
                return OK
            self._login_window_open = True

        def on_closed() -> None:
            # El cierre llega en el hilo de la interfaz: no se leen cookies ahí.
            threading.Thread(target=after_login, daemon=True).start()

        def after_login() -> None:
            sessions = self._sessions_payload()
            active = self._site_active(site)
            with self._lock:
                self._login_window_open = False
                self._emit({"type": "sessions", "sites": sessions})
                if self._closing:
                    return
                if active:
                    self._log(f"Sesión de {site.label} guardada.", LEVEL_OK)
                else:
                    self._log(
                        f"No se ha guardado ninguna sesión de {site.label}.",
                        LEVEL_WARN,
                    )
                if (
                    active
                    and self._failed_pending is not None
                    and self._failed_pending[4] == "login"
                    and self._failed_pending[5] == site.key
                ):
                    pending = self._failed_pending
                    self._failed_pending = None
                    self._pending.insert(0, pending[:4])
                    if self._job is None:
                        self._start_next()

        try:
            self._native.login(site.login_url, site.label, on_closed)
        except Exception:
            with self._lock:
                self._login_window_open = False
            raise
        return OK

    @_guarded
    def logout(self, site_key: object) -> dict[str, Any]:
        """Borra las cookies del sitio en el perfil de joseante."""
        site = self._site(site_key)
        if site is None:
            return {"error": f"No hay inicio de sesión para {site_key!r}."}
        self._native.logout(list(site.cookie_urls))
        sessions = self._sessions_payload()
        with self._lock:
            self._emit({"type": "sessions", "sites": sessions})
        return OK

    # --- Bienvenida ---------------------------------------------------------------

    def _encoder_text(self) -> str:
        """Línea del codificador; no prueba ffmpeg antes de instalar herramientas."""
        ready = self._tools_ready
        if ready is not None and not ready.is_set():
            return ENCODER_PENDING
        encoder = encoders.cached()
        return ENCODER_MISSING if encoder is None else f"✓ {encoder.label}"

    def _welcome_data(self) -> dict[str, Any]:
        """Datos de la bienvenida: carpeta, herramientas, codificador y marcador."""
        return {
            "output_dir": self._output_text,
            "tools": dict(self._tools_state),
            "encoder": self._encoder_text(),
            "bookmarklet": protocol.BOOKMARKLET,
            "instructions": WELCOME_INSTRUCTIONS,
            "session_note": WELCOME_SESSION_NOTE,
        }

    def _open_welcome(self) -> None:
        """Abre el diálogo modal de bienvenida."""
        self._open_dialog(
            None, DIALOG_WELCOME, self._welcome_data(), None, self._answer_welcome
        )

    @_guarded
    def show_welcome(self) -> dict[str, Any]:
        """Reabre la bienvenida desde F1; no la duplica si ya está abierta."""
        with self._lock:
            if any(d.kind == DIALOG_WELCOME for d in self._dialogs):
                return OK
            self._open_welcome()
        return OK

    @_guarded
    def refresh_encoder(self) -> dict[str, Any]:
        """Actualiza la línea del codificador tras instalar las herramientas."""
        with self._lock:
            welcome = next(
                (d for d in self._dialogs if d.kind == DIALOG_WELCOME), None
            )
            if welcome is not None:
                self._update_dialog(welcome, {"encoder": self._encoder_text()})
        return OK

    @_guarded
    def activate_bookmark(self) -> dict[str, Any]:
        """Registra `ytdlp://` y devuelve el código del marcador."""
        try:
            protocol.register(Path(sys.executable), protocol.register_extra_args())
        except protocol.ProtocolError as exc:
            message = f"No se pudo activar el marcador: {exc}."
            self._log(message, LEVEL_ERROR)
            return {"error": message}
        return {"bookmarklet": protocol.BOOKMARKLET}

    def _answer_welcome(self, dialog: _Dialog, value: Any) -> dict[str, Any]:
        """«Empezar»: guarda la carpeta, marca `first_run_done` y cierra."""
        if value is None:
            self._close_dialog(dialog, None)
            return OK
        if not isinstance(value, dict):
            raise _BadAnswer
        text = value.get("output_dir")
        if not isinstance(text, str):
            raise _BadAnswer
        text = text.strip()
        if not text:
            return self._reject_dialog(
                dialog, NO_OUTPUT_DIR_MESSAGE, FIELD_OUTPUT_DIR
            )
        self._set_output_text(text)
        self._emit_option(FIELD_OUTPUT_DIR, text)
        self._config.first_run_done = True
        error = self._save()
        self._close_dialog(dialog, OK)
        return {"error": error} if error else OK

    # --- Opciones -----------------------------------------------------------------

    def _save(self) -> str | None:
        """Escribe `config.ini`; devuelve el error, ya anotado, si no se pudo."""
        try:
            save_config(self._config, self._config_path)
        except OSError as exc:
            message = f"No se pudo guardar {self._config_path}: {exc}."
            self._log(message, LEVEL_ERROR)
            return message
        return None

    def _save_result(self) -> dict[str, Any]:
        error = self._save()
        return {"error": error} if error else OK

    @_guarded
    def set_option(self, key: str, value: object) -> dict[str, Any]:
        """Aplica una opción y la guarda al momento; `tab` no se guarda."""
        with self._lock:
            if key == "tab":
                return self._select_tab(value)
            if key in _TRIM_OPTIONS:
                return self._set_trim(key, value)
            error = self._apply_option(key, value)
            if error is not None:
                return {"error": error}
            return self._save_result()

    def _apply_option(self, key: str, value: object) -> str | None:
        """Cambia la opción en memoria; devuelve el error, sin repetir el valor."""
        invalid = f"Valor no válido para {key}."
        if key in _BOOL_OPTIONS:
            if not isinstance(value, bool):
                return invalid
            setattr(self._config, key, value)
        elif key in _BITRATE_OPTIONS:
            if value not in MP3_BITRATES:
                return invalid
            setattr(self._config, key, value)
        elif key == "video_quality":
            if value not in VIDEO_QUALITIES:
                return invalid
            self._config.video_quality = value
        elif key == "audio_format":
            if value not in AUDIO_FORMATS:
                return invalid
            self._config.audio_format = value
        elif key == "subtitle_langs":
            if not isinstance(value, str):
                return invalid
            self._config.subtitle_langs = (
                value.strip() or DEFAULT_SUBTITLE_LANGS
            )
        elif key == "soulseek_quality":
            if value not in SOULSEEK_QUALITIES:
                return invalid
            self._config.soulseek_quality = value
        elif key == "output_dir":
            if not isinstance(value, str):
                return invalid
            self._set_output_text(value)
        elif key in ("soulseek_user", "soulseek_password"):
            if not isinstance(value, str):
                return invalid
            self._set_account_field(key, value)
        elif key == "log_lines":
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                return invalid
            self._config.log_lines = value
        else:
            return f"Opción desconocida: {key}."
        return None

    def _set_output_text(self, text: str) -> None:
        """El texto vacío se queda en el campo y la config conserva la última carpeta."""
        self._output_text = text
        self._clear_field_error(FIELD_OUTPUT_DIR)
        if text.strip():
            self._config.output_dir = Path(text.strip())

    def _set_trim(self, key: str, value: object) -> dict[str, Any]:
        """Recorte por enlace: se queda en memoria y no se guarda en el INI."""
        if not isinstance(value, str):
            return {"error": f"Valor no válido para {key}."}
        self._trim[key] = value.strip()
        self._clear_field_error(key)
        return OK

    def _clear_trim(self) -> None:
        """Vacía los dos campos de recorte y se lo dice a la vista."""
        for key in (FIELD_TRIM_FROM, FIELD_TRIM_TO):
            if self._trim[key]:
                self._trim[key] = ""
                self._emit_option(key, "")
            self._clear_field_error(key)

    def _trim_error(self) -> str | None:
        """Valida los dos recortes; marca el campo que no cumple el formato."""
        for key in (FIELD_TRIM_FROM, FIELD_TRIM_TO):
            value = self._trim[key]
            if value and not TRIM_PATTERN.fullmatch(value):
                self._mark_field_error(key, TRIM_FORMAT_MESSAGE)
                return TRIM_FORMAT_MESSAGE
        return None

    def _set_account_field(self, key: str, value: str) -> None:
        """Usuario o contraseña nuevos: el resultado anterior de Probar ya no vale."""
        new = value.strip() if key == "soulseek_user" else value
        if new == getattr(self._config, key):
            return
        setattr(self._config, key, new)
        self._probe_id += 1
        self._probing = False
        self._probe_state = PROBE_STATE_IDLE
        self._probe_text = PROBE_IDLE
        self._emit_sources()
        self._emit_probe()

    def _select_tab(self, value: object) -> dict[str, Any]:
        if value not in TABS:
            return {"error": f"Pestaña desconocida: {value}."}
        self._tab = value
        self._config.tab = value
        self._emit_state()
        self._emit_option(FIELD_URL, self._urls[self._tab])
        return self._save_result()

    @_guarded
    def set_sources(self, order: object, off: object) -> dict[str, Any]:
        """Guarda orden y desmarcadas; rechazado, repinta lo que había."""
        with self._lock:
            error = self._sources_error(order, off)
            if error is not None:
                self._emit_sources()
                return {"error": error}
            self._config.source_order = tuple(order)
            self._config.source_off = tuple(s for s in order if s in off)
            self._emit_sources()
            return self._save_result()

    @staticmethod
    def _sources_error(order: object, off: object) -> str | None:
        if not isinstance(order, (list, tuple)) or not isinstance(off, (list, tuple)):
            return SOURCES_BAD_ORDER
        if sorted(map(str, order)) != sorted(DEFAULT_SOURCE_ORDER):
            return SOURCES_BAD_ORDER
        if any(source not in DEFAULT_SOURCE_ORDER for source in off):
            return SOURCES_BAD_OFF
        if set(off) >= set(DEFAULT_SOURCE_ORDER):
            return SOURCES_ALL_OFF
        return None

    def _emit_sources(self) -> None:
        self._emit({"type": "sources", **self._sources_payload()})

    def _sources_payload(self) -> dict[str, Any]:
        """Filas con su puesto, bloqueo de la última marcada y avisos."""
        config = self._config
        marked = sum(1 for s in config.source_order if s not in config.source_off)
        rows = []
        position = 0
        for source in config.source_order:
            enabled = source not in config.source_off
            position += 1 if enabled else 0
            rows.append(
                {
                    "source": source,
                    "label": trackmatch.SOURCE_LABELS[source],
                    "enabled": enabled,
                    "position": position if enabled else None,
                    "locked": enabled and marked == 1,
                }
            )
        soulseek_on = trackmatch.SOURCE_SOULSEEK not in config.source_off
        return {
            "rows": rows,
            "notice": SOURCES_NOTICE_ONE if marked == 1 else SOURCES_NOTICE_MANY,
            "notice_warn": marked == 1,
            "account_warning": (
                SOULSEEK_NO_ACCOUNT
                if soulseek_on and self._soulseek_settings() is None
                else ""
            ),
        }

    def _soulseek_settings(self) -> soulseek.SoulseekSettings | None:
        """Cuenta guardada en la config; ``None`` si falta usuario o contraseña."""
        config = self._config
        if not (config.soulseek_user.strip() and config.soulseek_password.strip()):
            return None
        return soulseek.SoulseekSettings(
            user=config.soulseek_user.strip(),
            password=config.soulseek_password,
            port=config.soulseek_port,
            quality=config.soulseek_quality,
            wait_seconds=config.soulseek_wait,
        )

    # --- Enlace, pestañas y carpeta -----------------------------------------------

    def _mark_field_error(self, field_name: str, text: str) -> None:
        self._field_errors.add(field_name)
        self._emit({"type": "field_error", "field": field_name, "text": text})

    def _clear_field_error(self, field_name: str) -> None:
        if field_name in self._field_errors:
            self._field_errors.discard(field_name)
            self._emit({"type": "field_error", "field": field_name, "text": ""})

    def _reject_field(self, field_name: str, message: str) -> dict[str, Any]:
        self._mark_field_error(field_name, message)
        self._log(message, LEVEL_ERROR)
        return {"error": message}

    @_guarded
    def set_url(self, text: str) -> dict[str, Any]:
        """Lo escrito en el enlace de la pestaña visible."""
        with self._lock:
            self._urls[self._tab] = text
            self._clear_field_error(FIELD_URL)
            return OK

    @_guarded
    def inspect(self, url: str) -> dict[str, Any]:
        """Sondea el enlace en un hilo y emite un evento ``link``.

        La música se decide por ``detect_service`` sin llamar a yt-dlp. Un
        resultado que ya no corresponde al campo visible se descarta.
        """
        text = url.strip() if isinstance(url, str) else ""
        if not text:
            return OK
        service = release.detect_service(text)
        if release.is_music_service(service):
            with self._lock:
                self._inspect_id += 1
                self._emit(
                    self._link_event(
                        text,
                        site=SERVICE_LABELS.get(service, service),
                        count=1,
                        music=True,
                        seen=self._seen_payload(text),
                    )
                )
            return OK
        cached = self._links.get(text)
        if cached is not None:
            with self._lock:
                self._inspect_id += 1
                self._emit(
                    self._link_event(
                        text,
                        seen=self._seen_payload(text),
                        **self._link_fields(cached),
                    )
                )
            return OK
        with self._lock:
            self._inspect_id += 1
            inspect_id = self._inspect_id
            tab = self._tab
        threading.Thread(
            target=self._inspect_worker,
            args=(text, tab, inspect_id),
            daemon=True,
        ).start()
        return OK

    def _inspect_worker(self, url: str, tab: str, inspect_id: int) -> None:
        """Hilo del sondeo: emite solo si el campo visible sigue siendo ese enlace."""
        info, error = self._probe_link(url, self._inspect_cancel)
        with self._lock:
            if inspect_id != self._inspect_id:
                return
            if self._tab != tab or self._urls.get(tab, "").strip() != url:
                return
            if info is not None:
                self._cache_link(url, info)
                self._emit(
                    self._link_event(
                        url,
                        seen=self._seen_payload(url),
                        **self._link_fields(info),
                    )
                )
            else:
                self._emit(
                    self._link_event(
                        url,
                        error=error,
                        seen=self._seen_payload(url),
                    )
                )

    def _probe_link(
        self, url: str, cancel: threading.Event | None = None
    ) -> tuple[probe.LinkInfo | None, str]:
        """Sondea sin lanzar: devuelve ``(info, "")`` o ``(None, error)``."""
        try:
            return (
                probe.probe(
                    url,
                    cookie_source=self._cookie_source(url),
                    cancel=cancel,
                ),
                "",
            )
        except probe.ProbeError as exc:
            return None, str(exc)

    def _cookie_source(self, url: str) -> cookies.CookieSource:
        """Cookies de la sesión propia del sitio o de Firefox; nunca lanza."""
        site = cookies.site_for(url)
        urls = list(site.cookie_urls) if site is not None else [url]
        try:
            records = self._native.cookies(urls)
        except Exception as exc:  # la ventana puede estar cerrándose
            self._log(f"No se pudieron leer las cookies: {exc}", LEVEL_WARN)
            records = []
        try:
            return cookies.cookie_source(url, records, self._config.cookies_file)
        except cookies.CookieError as exc:
            self._log(f"No se pudo preparar las cookies: {exc}", LEVEL_WARN)
            return cookies.CookieSource("none", "")

    def _cache_link(self, url: str, info: probe.LinkInfo) -> None:
        """Guarda el sondeo para no repetirlo; como mucho, 20 URL distintas."""
        self._links[url] = info
        while len(self._links) > LINK_CACHE_MAX:
            self._links.pop(next(iter(self._links)))

    @staticmethod
    def _link_fields(info: probe.LinkInfo) -> dict[str, Any]:
        """Campos del evento ``link`` que vienen del sondeo."""
        return {
            "site": info.site,
            "title": info.title,
            "count": info.count,
            "is_list": info.is_list,
            "list_kind": info.list_kind,
            "has_list_param": info.has_list_param,
        }

    def _link_event(
        self,
        url: str,
        *,
        site: str = "",
        title: str = "",
        count: int = 0,
        is_list: bool = False,
        list_kind: str = probe.LIST_KIND_PLAYLIST,
        has_list_param: bool = False,
        music: bool = False,
        error: str = "",
        seen: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Evento ``link`` para la línea de detección de la vista."""
        return {
            "type": "link",
            "url": url,
            "site": site,
            "title": title,
            "count": count,
            "is_list": is_list,
            "list_kind": list_kind,
            "has_list_param": has_list_param,
            "music": music,
            "error": error,
            "seen": seen,
        }

    def _resolve_request(self, job: _Job) -> pipeline.JobRequest:
        """Con alcance sin elegir, sondea y aplica la regla post→all, resto→one."""
        request = job.request
        if job.scope != "":
            return request
        info = self._links.get(job.url)
        if info is None:
            with self._lock:
                if job is not self._job:
                    return request
                self._log(ANALYZING_MESSAGE, LEVEL_INFO, job.service)
            info, error = self._probe_link(job.url, job.cancel)
            if info is None:
                with self._lock:
                    if job is self._job:
                        self._log(
                            PROBE_FAILED_MESSAGE.format(error=error), LEVEL_WARN
                        )
                return request
            with self._lock:
                self._cache_link(job.url, info)
        scope = (
            "all"
            if info.is_list and info.list_kind == probe.LIST_KIND_POST
            else "one"
        )
        return replace(
            request,
            playlist=scope == "all",
            album=False,
        )

    @_guarded
    def paste(self) -> dict[str, Any]:
        """Lleva el portapapeles a la pestaña que le toca, sin arrancar."""
        text = self._native.clipboard_get().strip()
        with self._lock:
            if not text:
                self._log(CLIPBOARD_EMPTY_MESSAGE, LEVEL_WARN)
                return {"error": CLIPBOARD_EMPTY_MESSAGE}
            self._place_url(text, release.detect_service(text))
            self._emit_state()
            return self._save_result()

    def _place_url(self, url: str, service: str) -> None:
        """Coloca la URL en su pestaña: la música siempre va a Audio."""
        tab = TAB_AUDIO if release.is_music_service(service) else self._tab
        self._tab = tab
        self._config.tab = tab
        self._urls[tab] = url
        self._clear_field_error(FIELD_URL)
        self._emit_option(FIELD_URL, url)

    @staticmethod
    def _url_is_valid(url: str, service: str) -> bool:
        prefixes = ["http://", "https://"]
        if service == release.SERVICE_SPOTIFY:
            prefixes.append("spotify:")
        return url.startswith(tuple(prefixes))

    def _validated_output_dir(self) -> dict[str, Any] | None:
        """Crea la carpeta destino si falta; devuelve el error si no vale."""
        text = self._output_text.strip()
        if not text:
            return self._reject_field(FIELD_OUTPUT_DIR, NO_OUTPUT_DIR_MESSAGE)
        try:
            Path(text).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            message = f"No se pudo crear la carpeta destino: {exc}."
            return self._reject_field(FIELD_OUTPUT_DIR, message)
        self._clear_field_error(FIELD_OUTPUT_DIR)
        return None

    @_guarded
    def browse_folder(self) -> dict[str, Any]:
        """Elige la carpeta con el diálogo nativo y la guarda al momento."""
        selected = self._native.folder()
        if not selected:
            return OK
        with self._lock:
            self._set_output_text(selected)
            self._emit_option(FIELD_OUTPUT_DIR, selected)
            return self._save_result()

    @_guarded
    def open_folder(self) -> dict[str, Any]:
        """Abre la carpeta destino en el Explorador de Windows."""
        with self._lock:
            path = self._output_text.strip()
            problem = None
            if not path:
                problem = ("Elige una carpeta antes de abrirla.", LEVEL_WARN)
            elif not Path(path).is_dir():
                problem = (f"La carpeta no existe: {path}.", LEVEL_ERROR)
            if problem is not None:
                self._log(*problem)
                return {"error": problem[0]}
        try:
            os.startfile(path)
        except OSError as exc:
            message = f"No se pudo abrir la carpeta: {exc}."
            self._log(message, LEVEL_ERROR)
            return {"error": message}
        return OK

    @_guarded
    def open_source(self, index: object) -> dict[str, Any]:
        """Abre en el navegador la página del candidato que se dio por bueno."""
        valid = isinstance(index, int) and not isinstance(index, bool)
        with self._lock:
            row = self._tracks.get(index) if valid else None
            if row is None:
                return {"error": OPEN_SOURCE_NO_TRACK}
            url = row.get("url", "")
        if not url or not _is_browser_url(url):
            return {"error": OPEN_SOURCE_NO_URL}
        if webbrowser.open(url, new=1) is False:
            return {"error": OPEN_SOURCE_NO_BROWSER}
        return OK

    @_guarded
    def open_repository(self) -> dict[str, Any]:
        """Abre en el navegador el repositorio del programa, desde «Acerca de»."""
        if webbrowser.open(about.REPOSITORY_URL, new=1) is False:
            return {"error": OPEN_SOURCE_NO_BROWSER}
        return OK

    def _ready_track_path(
        self, index: object
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Ruta de una fila lista, leída con el cerrojo; si no vale, su error."""
        valid = isinstance(index, int) and not isinstance(index, bool)
        with self._lock:
            row = self._tracks.get(index) if valid else None
            phase = row.get("phase") if row is not None else None
            path = row.get("path", "") if row is not None else ""
        if row is None:
            return None, {"error": OPEN_TRACK_NO_TRACK}
        if phase != jobevents.PHASE_DONE:
            return None, {"error": OPEN_TRACK_NOT_DONE}
        if not path:
            return None, {"error": OPEN_TRACK_NO_PATH}
        return path, None

    @_guarded
    def open_track_file(self, index: object) -> dict[str, Any]:
        """Abre con su programa asociado el fichero de una pista terminada."""
        path, error = self._ready_track_path(index)
        if error is not None:
            return error
        if not Path(path).is_file():
            message = OPEN_TRACK_MISSING.format(path=path)
            self._log(message, LEVEL_ERROR)
            return {"error": message}
        try:
            os.startfile(path)
        except OSError as exc:
            message = OPEN_TRACK_FILE_FAILED.format(error=exc)
            self._log(message, LEVEL_ERROR)
            return {"error": message}
        return OK

    @_guarded
    def open_track_folder(self, index: object) -> dict[str, Any]:
        """Abre el Explorador con el fichero seleccionado; si falta, abre su carpeta."""
        path, error = self._ready_track_path(index)
        if error is not None:
            return error
        file_path = Path(path)
        if not file_path.is_file():
            folder = file_path.parent
            if not folder.is_dir():
                message = OPEN_TRACK_MISSING.format(path=path)
                self._log(message, LEVEL_ERROR)
                return {"error": message}
            try:
                os.startfile(str(folder))
            except OSError as exc:
                message = OPEN_TRACK_FOLDER_FAILED.format(error=exc)
                self._log(message, LEVEL_ERROR)
                return {"error": message}
            return OK
        try:
            subprocess.Popen(
                f'explorer /select,"{path}"',
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError as exc:
            message = OPEN_TRACK_FOLDER_FAILED.format(error=exc)
            self._log(message, LEVEL_ERROR)
            return {"error": message}
        return OK

    @_guarded
    def open_result_file(self, index: object) -> dict[str, Any]:
        """Abre con su programa el fichero terminado que indica la ficha final."""
        valid = isinstance(index, int) and not isinstance(index, bool)
        with self._lock:
            path = (
                self._summary_paths[index]
                if valid and 0 <= index < len(self._summary_paths)
                else None
            )
        if path is None:
            self._log(OPEN_TRACK_NO_TRACK, LEVEL_ERROR)
            return {"error": OPEN_TRACK_NO_TRACK}
        if not path.is_file():
            message = OPEN_TRACK_MISSING.format(path=path)
            self._log(message, LEVEL_ERROR)
            return {"error": message}
        try:
            os.startfile(str(path))
        except OSError as exc:
            message = OPEN_TRACK_FILE_FAILED.format(error=exc)
            self._log(message, LEVEL_ERROR)
            return {"error": message}
        return OK

    # --- Historial (API) ----------------------------------------------------------

    @_guarded
    def history(self) -> dict[str, Any]:
        """Las descargas terminadas, de la más nueva a la más vieja."""
        with self._lock:
            return {"ok": True, "entries": self._history_payload()}

    @_guarded
    def open_history(self, index: object) -> dict[str, Any]:
        """Abre el fichero de una entrada o, si son varios, su carpeta."""
        valid = isinstance(index, int) and not isinstance(index, bool)
        with self._lock:
            entry = (
                self._history[index]
                if valid and 0 <= index < len(self._history)
                else None
            )
        if entry is None:
            self._log(HISTORY_BAD_INDEX, LEVEL_ERROR)
            return {"error": HISTORY_BAD_INDEX}
        existing = [Path(path) for path in entry.paths if Path(path).is_file()]
        if len(existing) == 1:
            try:
                os.startfile(str(existing[0]))
            except OSError as exc:
                message = OPEN_TRACK_FILE_FAILED.format(error=exc)
                self._log(message, LEVEL_ERROR)
                return {"error": message}
            return OK
        if not existing:
            message = HISTORY_MISSING.format(folder=entry.folder)
            self._log(message, LEVEL_ERROR)
            return {"error": message}
        folder = Path(entry.folder)
        if not folder.is_dir():
            message = HISTORY_MISSING.format(folder=entry.folder)
            self._log(message, LEVEL_ERROR)
            return {"error": message}
        try:
            os.startfile(str(folder))
        except OSError as exc:
            message = OPEN_TRACK_FOLDER_FAILED.format(error=exc)
            self._log(message, LEVEL_ERROR)
            return {"error": message}
        return OK

    # --- Reintentar y actualizar herramientas -------------------------------------

    @_guarded
    def retry_failed(self) -> dict[str, Any]:
        """Vuelve a lanzar el último trabajo fallido, o lo pone en la cola."""
        with self._lock:
            pending = self._failed_pending
            if pending is None:
                self._log(RERUN_NONE_MESSAGE, LEVEL_WARN)
                return {"error": RERUN_NONE_MESSAGE}
            self._failed_pending = None
            if self._job is None:
                result = self._start(*pending[:4], announce=False)
                if "error" in result:
                    self._failed_pending = pending
                return result
            self._pending.insert(0, pending[:4])
            self._emit_state()
            return OK

    @_guarded
    def update_tools(self) -> dict[str, Any]:
        """Actualiza yt-dlp en un hilo; al acabar reintenta el trabajo fallido."""
        with self._lock:
            if self._updating_tools:
                return {"error": UPDATE_BUSY_MESSAGE}
            self._updating_tools = True
        threading.Thread(target=self._update_tools_worker, daemon=True).start()
        return OK

    def _update_tools_worker(self) -> None:
        """Actualiza las herramientas y decide si merece la pena reintentar."""
        try:
            result = tools.ensure_tools(data_dir(), self.log_tools, interval_hours=0)
        except Exception as exc:  # red de seguridad del hilo
            result = None
            error = f"{type(exc).__name__}: {exc}"
        else:
            error = ""
        with self._lock:
            self._updating_tools = False
            if self._closing:
                return
            if result is None:
                self._log(f"{UPDATE_FAILED_MESSAGE} {error}", LEVEL_ERROR)
                return
            if not result.ok:
                self._log(UPDATE_FAILED_MESSAGE, LEVEL_ERROR)
                return
            pending = self._failed_pending
            if pending is None:
                self._log(UPDATE_NOTHING_TO_RETRY, LEVEL_WARN)
                return
            self._failed_pending = None
            if self._job is None:
                result = self._start(*pending[:4], announce=False)
                if "error" in result:
                    self._failed_pending = pending
            else:
                self._pending.insert(0, pending[:4])
                self._emit_state()

    # --- Descargar y cola ---------------------------------------------------------

    @_guarded
    def submit(self, text: str, scope: str = "") -> dict[str, Any]:
        """Descargar o, con un trabajo en marcha, añadir a la cola.

        ``scope`` es ``"one"``, ``"all"``, ``"album"`` o ``""`` (sin elegir).
        """
        url = text.strip()
        with self._lock:
            self._urls[self._tab] = url
            if scope not in SCOPES:
                return self._reject_field(FIELD_URL, BAD_SCOPE_MESSAGE)
            section_from = self._trim[FIELD_TRIM_FROM]
            section_to = self._trim[FIELD_TRIM_TO]
            if self._job is None:
                return self._start(
                    url,
                    scope,
                    section_from,
                    section_to,
                    announce=True,
                    from_submit=True,
                )
            service = release.detect_service(url)
            error = self._url_error(url, service)
            if error is not None:
                return self._reject_field(FIELD_URL, error)
            trim_error = self._trim_error()
            if trim_error is not None:
                self._log(trim_error, LEVEL_ERROR)
                return {"error": trim_error}
            self._urls[self._tab] = ""
            self._clear_field_error(FIELD_URL)
            self._emit_option(FIELD_URL, "")
            self._add_pending(url, scope, section_from, section_to)
            self._clear_trim()
            return OK

    def enqueue_url(self, url: str) -> None:
        """URL llegada de fuera: a la cola o, si está parado, enruta y arranca."""
        url = url.strip()
        if not url:
            return
        with self._lock:
            if self._job is not None:
                # No se tocan pestañas ni campos mientras el usuario escribe.
                self._add_pending(url, "", "", "")
            else:
                self._start(url, "", "", "", announce=False)

    def _add_pending(
        self,
        url: str,
        scope: str,
        section_from: str,
        section_to: str,
    ) -> None:
        self._pending.append((url, scope, section_from, section_to))
        self._log(
            f"Añadido a la cola: {url} ({len(self._pending)} pendientes).", LEVEL_INFO
        )
        self._emit_state()

    def _url_error(self, url: str, service: str) -> str | None:
        if not url:
            return EMPTY_URL_MESSAGE
        return None if self._url_is_valid(url, service) else BAD_URL_MESSAGE

    @_guarded
    def remove_queued(self, index: object) -> dict[str, Any]:
        """Quita de la cola la URL en esa posición."""
        with self._lock:
            valid = isinstance(index, int) and not isinstance(index, bool)
            if not valid or not 0 <= index < len(self._pending):
                return {"error": f"La cola no tiene la posición {index}."}
            del self._pending[index]
            self._emit_state()
            return OK

    def _start(
        self,
        url: str,
        scope: str,
        section_from: str,
        section_to: str,
        announce: bool,
        from_submit: bool = False,
    ) -> dict[str, Any]:
        """Valida y lanza; `announce` avisa si el enlace cambia de pestaña."""
        if self._closing:
            return {"error": CLOSING_MESSAGE}
        if not url:
            return self._reject_field(FIELD_URL, EMPTY_URL_MESSAGE)
        if self._probing:
            # La prueba tiene la cuenta abierta: otra sesión la expulsaría.
            self._log(PROBE_BLOCKS_START, LEVEL_WARN)
            return {"error": PROBE_BLOCKS_START}
        service = release.detect_service(url)
        music = release.is_music_service(service)
        if music and self._tab != TAB_AUDIO:
            self._urls[self._tab] = ""
            if announce:
                label = SERVICE_LABELS.get(service, service)
                self._log(
                    f"Es un enlace de {label}: se descarga desde la pestaña "
                    f"{TAB_LABELS[TAB_AUDIO]}.",
                    LEVEL_INFO,
                )
        self._place_url(url, service)
        error = self._url_error(url, service)
        if error is not None:
            self._emit_state()
            return self._reject_field(FIELD_URL, error)
        if from_submit:
            trim_error = self._trim_error()
            if trim_error is not None:
                self._emit_state()
                self._log(trim_error, LEVEL_ERROR)
                return {"error": trim_error}
        rejected = self._validated_output_dir()
        if rejected is not None:
            self._emit_state()
            return rejected
        self._save()
        if from_submit:
            self._clear_trim()
        self._launch(url, service, scope, section_from, section_to)
        return OK

    def _launch(
        self,
        url: str,
        service: str,
        scope: str = "",
        section_from: str = "",
        section_to: str = "",
    ) -> None:
        with self._lock:
            self._last_music = None
        music = release.is_music_service(service)
        if music:
            request = self._music_request(url)
        else:
            request = self._generic_request(url, scope, section_from, section_to)
        job = _Job(
            service=service,
            url=url,
            kind=KIND_MUSIC if music else KIND_VIDEO,
            mp3=music or self._tab == TAB_AUDIO,
            request=request,
            title=url,
            scope=scope,
            section_from=section_from,
            section_to=section_to,
        )
        self._reset_job_state(job)
        self._taskbar.set_state(TASKBAR_RUNNING)
        self._emit_state()
        self._emit_job(job)
        self._emit_probe()
        self._log(f"Iniciando descarga: {url}", LEVEL_INFO)
        if music and self._soulseek_skipped(request):
            self._log(SOULSEEK_SKIPPED_MESSAGE, LEVEL_WARN)
        job.thread = threading.Thread(target=self._run_worker, args=(job,), daemon=True)
        job.thread.start()
        threading.Thread(target=self._tick, args=(job,), daemon=True).start()

    def _reset_job_state(self, job: _Job) -> None:
        self._job = job
        self._state = STATE_RUNNING
        self._started_at = self._clock()
        self._final_elapsed = 0.0
        self._tracks.clear()
        self._counted_bytes.clear()
        self._track_totals.clear()
        self._source_states.clear()
        self._progress = None
        self._summary = None
        self._summary_paths = []

    def _emit_job(self, job: _Job) -> None:
        self._job_info = {
            "kind": job.kind,
            "url": job.url,
            "title": job.title,
            "total": job.total,
            "mp3": job.mp3,
        }
        self._emit({"type": "job", **self._job_info})

    def _generic_request(
        self,
        url: str,
        scope: str,
        section_from: str,
        section_to: str,
    ) -> pipeline.JobRequest:
        """Petición de un enlace genérico: vídeo o audio según la pestaña."""
        config = self._config
        audio_only = self._tab == TAB_AUDIO
        return pipeline.JobRequest(
            url=url,
            output_dir=config.output_dir,
            audio_only=audio_only,
            playlist=scope in ("all", "album"),
            album=audio_only and scope == "album",
            mp3_bitrate=config.mp3_bitrate,
            audio_format=config.audio_format,
            video_quality=config.video_quality,
            subtitles=config.subtitles,
            subtitle_langs=config.subtitle_langs,
            section_from=section_from,
            section_to=section_to,
        )

    def _music_sources(self) -> tuple[str, ...]:
        """Fuentes marcadas, en orden; sin cuenta, Soulseek se quita.

        Si Soulseek es la única marcada se deja: ``music_job`` da entonces el error
        que explica qué hacer, en vez de un trabajo sin ninguna fuente.
        """
        config = self._config
        order = tuple(s for s in config.source_order if s not in config.source_off)
        if self._soulseek_settings() is not None:
            return order
        rest = tuple(s for s in order if s != trackmatch.SOURCE_SOULSEEK)
        return rest or order

    def _music_request(self, url: str) -> music_job.MusicRequest:
        config = self._config
        return music_job.MusicRequest(
            url=url,
            output_dir=config.output_dir,
            mp3_bitrate=config.mp3_bitrate,
            source_order=self._music_sources(),
            soulseek=self._soulseek_settings(),
        )

    def _soulseek_skipped(self, request: music_job.MusicRequest) -> bool:
        """¿Soulseek estaba marcado y este trabajo lo salta por falta de cuenta?"""
        source = trackmatch.SOURCE_SOULSEEK
        return (
            source not in self._config.source_off
            and source not in request.source_order
        )


    def _remember_music(
        self,
        job: _Job,
        fetched: release.Release,
        choice: release.ReleaseChoice,
        cover: Path | None,
    ) -> None:
        """Guarda lo necesario para reintentar pistas de este trabajo."""
        request = job.request
        in_collection = fetched.kind in (release.KIND_ALBUM, release.KIND_PLAYLIST)
        if in_collection:
            tags = release.track_tags(fetched, fetched.tracks[0], choice)
            destination = request.output_dir / album.album_folder_name(tags)
        else:
            destination = request.output_dir
        with self._lock:
            self._last_music = {
                "release": fetched,
                "choice": choice,
                "destination": destination,
                "in_collection": in_collection,
                "cover_url": fetched.cover_url,
                "cover_path": cover,
                "request": request,
                "service": job.service,
                "title": job.title,
            }

    def _remember_release(
        self, job: _Job, fetched: release.Release, choice: release.ReleaseChoice
    ) -> None:
        """Fija el trabajo de música en cuanto se conocen lanzamiento y elección."""
        if job is not self._job:
            return
        with self._lock:
            previous = self._last_music or {}
        cover = previous.get("cover_path") if previous else None
        self._remember_music(job, fetched, choice, cover)

    @_guarded
    def retry_track(self, index: object, mode: object, link: str = "") -> dict[str, Any]:
        """Vuelve a poner en los carriles una pista fallida, saltada o cancelada."""
        if isinstance(index, bool) or not isinstance(index, int):
            return {"error": "El índice de la pista no es válido."}
        row = self._tracks.get(index)
        if row is None:
            return {"error": "No hay ninguna fila con ese índice."}
        if row["phase"] not in _MISSING_PHASES | {jobevents.PHASE_CANCELLED}:
            return {"error": "Esa pista no está fallida, saltada ni cancelada."}
        if mode not in (
            music_job.RETRY_SOULSEEK,
            music_job.RETRY_ALL,
            music_job.RETRY_LINK,
        ):
            return {"error": "Modo de reintento desconocido."}
        last = self._last_music
        if last is None:
            return {"error": "No hay un trabajo de música reciente que reintentar."}
        settings = self._soulseek_settings()
        if mode == music_job.RETRY_SOULSEEK and settings is None:
            return {
                "error": "Configura la cuenta de Soulseek en la pestaña Spotify"
            }
        candidate = None
        if mode == music_job.RETRY_LINK:
            try:
                candidate = finder.candidate_from_url(link)
            except ValueError as exc:
                return {"error": str(exc)}
        request = last["request"]
        destination = last["destination"]
        flac_folder = destination.with_name(f"{destination.name} [FLAC]")
        if not destination.is_dir() and flac_folder.is_dir():
            destination = flac_folder
        if mode == music_job.RETRY_SOULSEEK:
            order = (trackmatch.SOURCE_SOULSEEK,)
        else:
            order = request.source_order
        retry = music_job.MusicRetry(
            release=last["release"],
            choice=last["choice"],
            destination=destination,
            output_dir=request.output_dir,
            cookie_source=request.cookie_source,
            mp3_bitrate=request.mp3_bitrate,
            source_order=order,
            soulseek=settings if settings is not None else request.soulseek,
            cover_url=last["cover_url"],
            cover_path=last["cover_path"],
            in_collection=last["in_collection"],
            service=last.get("service", release.SERVICE_SPOTIFY),
            title=last.get("title", ""),
            tracks=(
                music_job.RetryTrack(
                    index=index + 1,
                    mode=mode,
                    candidate=candidate,
                ),
            ),
        )
        with self._lock:
            self._retries.append(retry)
            self._start_retries()
        return OK

    def _start_retries(self) -> None:
        """Arranca el hilo de reintentos si no hay trabajo ni otro hilo vivo."""
        with self._lock:
            if self._job is not None:
                return
            if self._retry_thread is not None and self._retry_thread.is_alive():
                return
            self._retry_thread = threading.Thread(
                target=self._drain_retries, daemon=True
            )
            self._retry_thread.start()

    def _drain_retries(self) -> None:
        """Ejecuta los reintentos pendientes, uno detrás de otro.

        Al quedarse sin nada, el hilo se marca terminado con el mismo cerrojo:
        un reintento que llegue justo después arranca otro hilo y no se pierde.
        """
        while True:
            with self._lock:
                if not self._retries:
                    self._retry_thread = None
                    return
                retry = self._retries.pop(0)
            self._run_retry(retry)

    def _run_retry(self, retry: music_job.MusicRetry) -> None:
        """Ejecuta un reintento y deja las filas y el resumen al día."""
        retry = replace(
            retry, cookie_source=self._cookie_source(retry.release.url)
        )
        request = music_job.MusicRequest(
            url=retry.release.url,
            output_dir=retry.output_dir,
            cookie_source=retry.cookie_source,
            mp3_bitrate=retry.mp3_bitrate,
            source_order=retry.source_order,
            soulseek=retry.soulseek,
        )
        job = _Job(
            service=retry.service,
            url=retry.release.url,
            kind=KIND_MUSIC,
            mp3=True,
            request=request,
            title=retry.title or retry.release.title,
            total=len(retry.release.tracks),
        )
        with self._lock:
            self._retry_job = job
        progress = functools.partial(self._on_retry_progress, job)
        paths: list[Path] = []
        try:
            paths = music_job.run_music_retry(
                retry,
                progress,
                on_review=functools.partial(self._review_tracks, job),
                on_notice=lambda text: self._log(text, LEVEL_INFO),
                on_warning=lambda text: self._log(text, LEVEL_WARN),
                on_retry_update=self._retry_update,
                cancel=job.cancel,
                on_track=functools.partial(self._on_retry_track, job),
                on_source=functools.partial(self._on_source, job),
                on_queue_choice=functools.partial(self._queue_choice, job),
            )
        except pipeline.JobError as exc:
            if job.cancel.is_set():
                self._log(CANCELLED_MESSAGE, LEVEL_WARN)
            else:
                self._log(f"Error al reintentar: {exc}", LEVEL_ERROR)
        except Exception as exc:  # red de seguridad del hilo
            self._log(f"Error al reintentar: {type(exc).__name__}: {exc}", LEVEL_ERROR)
        else:
            self._log(f"Reintento terminado: {len(paths)} pistas.", LEVEL_OK)
        finally:
            with self._lock:
                if self._retry_job is job:
                    self._retry_job = None
                if self._job is None:
                    self._stop_open_rows()
                if paths:
                    self._retarget_done_rows(retry.destination, paths[0].parent)
                self._emit_retry_summary(
                    paths[0].parent if paths else None
                )

    def _on_retry_track(self, job: _Job, update: jobevents.TrackUpdate) -> None:
        """Una fila del reintento sustituye a la suya en la misma tabla."""
        with self._lock:
            if job is not self._retry_job or job.cancel.is_set():
                return
            row = asdict(update)
            self._tracks[update.index] = row
            self._count_bytes(update)
            self._emit({"type": "track", **row})

    def _retarget_done_rows(self, current: Path, target: Path) -> None:
        """Lleva las filas listas de la carpeta vieja a la nueva y las reemite."""
        if current == target:
            return
        with self._lock:
            for row in self._tracks.values():
                if row["phase"] != jobevents.PHASE_DONE:
                    continue
                path = row.get("path", "")
                if not path:
                    continue
                file_path = Path(path)
                if file_path.parent != current:
                    continue
                row["path"] = str(target / file_path.name)
                self._emit({"type": "track", **row})

    def _on_retry_progress(self, job: _Job, progress: pipeline.JobProgress) -> None:
        """El progreso del reintento no pisa el del trabajo principal si sigue vivo."""
        with self._lock:
            if job is not self._retry_job:
                return
            labels = STAGE_LABELS_AUDIO
            self._progress = {
                "stage": progress.stage,
                "label": labels.get(progress.stage, STAGE_LABEL_OTHER),
                "fraction": progress.fraction,
                "speed": progress.speed,
                "eta": progress.eta if math.isfinite(progress.eta) else None,
                "bytes_done": sum(self._counted_bytes.values()),
                "message": progress.message,
            }
            self._emit({"type": "progress", **self._progress})

    def _emit_retry_summary(self, folder: Path | None = None) -> None:
        """Resumen con las filas actuales: listas, fallidas y saltadas."""
        with self._lock:
            rows = [self._tracks[i] for i in sorted(self._tracks)]
            if not rows:
                return
            done = [row for row in rows if row["phase"] == jobevents.PHASE_DONE]
            missing = [
                {
                    "number": row["number"],
                    "title": row["title"],
                    "phase": row["phase"],
                    "source": row["source"],
                    "reason": self._missing_reason(row),
                }
                for row in rows
                if row["phase"] in _MISSING_PHASES
            ]
            last = self._last_music or {}
            self._summary_paths = []
            self._summary = {
                "kind": KIND_MUSIC,
                "title": last.get("title", ""),
                "done": len(done),
                "total": len(rows),
                "failed": missing,
                "format": (self._summary or {}).get("format", ""),
                "folder": str(folder or last.get("destination", "")),
                "elapsed": self._elapsed(),
                "text": f"incompleto, faltan {len(missing)}" if missing else "terminado",
                "hint": "",
                "action": "",
                "detail": "",
                "files": [],
            }
            self._emit({"type": "summary", **self._summary})

    def _tick(self, job: _Job) -> None:
        """Hilo del reloj: reenvía el tiempo transcurrido mientras dure el trabajo."""
        while not job.stop.wait(TICK_SECONDS):
            with self._lock:
                if job is self._job:
                    self._emit_state()

    @_guarded
    def cancel(self) -> dict[str, Any]:
        """Para toda la actividad: trabajo, reintento en curso y reintentos pendientes.

        Las filas sin acabar pasan al momento a «cancelada»; la cola de trabajos se
        vacía cuando el trabajo acabe de pararse.
        """
        with self._lock:
            self._retries.clear()
            for job in (self._job, self._retry_job):
                if job is not None:
                    self._cancel_job(job)
            self._stop_open_rows()
            return OK

    def _cancel_job(self, job: _Job) -> None:
        job.cancel.set()
        self._release_dialogs(job)
        self._player.stop()

    def _stop_open_rows(self) -> None:
        """Marca «cancelada» cada fila sin acabar y la reemite (con el cerrojo tomado).

        Vale para cancelar y para un trabajo que falla: ninguna fila se queda
        congelada en «buscando» o «bajando» cuando ya nada la mueve.
        """
        for index, row in self._tracks.items():
            if row["phase"] in _SETTLED_PHASES:
                continue
            self._counted_bytes[index] = 0
            row.update(
                phase=jobevents.PHASE_CANCELLED, speed=0.0, waited=0.0, wait_limit=0.0
            )
            self._emit({"type": "track", **row})

    def close(self) -> None:
        """Cierre de ventana: cancela, libera diálogos, guarda y espera al hilo."""
        with self._lock:
            self._closing = True
            self._pending.clear()
            self._probe_id += 1
            self._inspect_id += 1
            self._inspect_cancel.set()
            job = self._job
            if job is not None:
                self._cancel_job(job)
            else:
                self._player.stop()
            self._save()
        if job is not None:
            job.thread.join(JOB_STOP_SECONDS)
            if job.thread.is_alive():
                log.warning(
                    "El trabajo de %s no terminó en %s s tras cancelarlo; "
                    "se cierra sin esperarlo.",
                    job.url,
                    JOB_STOP_SECONDS,
                )

    # --- Hilo de trabajo ----------------------------------------------------------

    def _wait_for_tools(self, job: _Job) -> bool:
        """Espera a que acabe la instalación; `False` si el trabajo se cancela."""
        ready = self._tools_ready
        if ready is None or ready.is_set():
            return True
        with self._lock:
            if job is not self._job:
                return False
            self._log(WAITING_TOOLS_MESSAGE, LEVEL_INFO)
        if job.cancel.is_set():
            self._job_cancelled(job)
            return False
        while not ready.wait(TOOLS_WAIT_SECONDS):
            if job.cancel.is_set():
                self._job_cancelled(job)
                return False
        return True

    def _run_worker(self, job: _Job) -> None:
        """Hilo del trabajo: el resultado acaba siempre en un cierre del ciclo."""
        try:
            if not self._wait_for_tools(job):
                return
            paths = self._run_job(job)
        except pipeline.JobError as exc:
            if job.cancel.is_set():
                self._job_cancelled(job)
            else:
                self._job_failed(job, str(exc))
        except Exception as exc:  # red de seguridad del hilo
            self._job_failed(job, f"{type(exc).__name__}: {exc}")
        else:
            self._job_finished(job, paths if isinstance(paths, list) else [paths])

    def _run_job(self, job: _Job) -> list[Path]:
        progress = functools.partial(self._on_progress, job)
        # Las cookies se leen en el hilo del trabajo, nunca con el cerrojo tomado.
        job.request = replace(
            job.request, cookie_source=self._cookie_source(job.url)
        )
        if job.kind == KIND_VIDEO:
            request = self._resolve_request(job)
            if not job.mp3:
                self._notice_encoder_once(job)
            return pipeline.run_job(
                request,
                progress,
                on_retry_update=self._retry_update,
                on_choose_artist=functools.partial(self._choose_artist, job),
                cancel=job.cancel,
                on_title=functools.partial(self._on_video_title, job),
                on_notice=functools.partial(self._on_notice, job, LEVEL_WARN),
            )
        return music_job.run_music_job(
            job.request,
            progress,
            on_confirm=functools.partial(self._confirm_album, job),
            on_confirm_playlist=functools.partial(self._confirm_playlist, job),
            on_review=functools.partial(self._review_tracks, job),
            on_notice=functools.partial(self._on_notice, job, LEVEL_INFO),
            on_warning=functools.partial(self._on_notice, job, LEVEL_WARN),
            on_retry_update=self._retry_update,
            cancel=job.cancel,
            on_track=functools.partial(self._on_track, job),
            on_source=functools.partial(self._on_source, job),
            on_queue_choice=functools.partial(self._queue_choice, job),
            on_release=functools.partial(self._remember_release, job),
        )

    def _notice_encoder_once(self, job: _Job) -> None:
        """Avisa una sola vez por sesión si no hay codificador por hardware."""
        with self._lock:
            if self._encoder_noticed:
                return
        encoder = encoders.cached()
        with self._lock:
            if self._encoder_noticed or job is not self._job:
                return
            self._encoder_noticed = True
            if encoder is None:
                self._log(NO_ENCODER_NOTICE, LEVEL_WARN)

    def _retry_update(self) -> bool:
        """Actualiza yt-dlp y decide si merece la pena reintentar."""
        return updater.force_update(self._config, self._config_path).updated

    def _on_video_title(self, job: _Job, title: str) -> None:
        # Hasta ahora el trabajo se llamaba como su URL; el primer título real
        # pasa a la ficha final y al historial.
        if job.title == job.url:
            job.title = title
        self._on_notice(job, LEVEL_INFO, VIDEO_TITLE_MESSAGE.format(title=title))

    def _on_notice(self, job: _Job, level: str, text: str) -> None:
        with self._lock:
            if job is self._job:
                self._log(text, level, job.service)

    def _on_track(self, job: _Job, update: jobevents.TrackUpdate) -> None:
        with self._lock:
            if job is not self._job or job.cancel.is_set():
                return
            if not job.titled:
                # Una pista suelta no pasa por ningún diálogo de confirmación.
                job.titled = True
                job.title = f"{update.artist} — {update.title}"
                job.total = 1
                self._emit_job(job)
            row = asdict(update)
            self._tracks[update.index] = row
            self._count_bytes(update)
            self._emit({"type": "track", **row})

    def _count_bytes(self, update: jobevents.TrackUpdate) -> None:
        """Bytes reales de la pista; lo que falla o se reintenta deja de contar."""
        index = update.index
        total = update.total or self._track_totals.get(index, 0)
        if update.phase == jobevents.PHASE_DOWNLOADING:
            counted = update.bytes
        elif update.phase in _KEPT_BYTES_PHASES:
            counted = total or max(update.bytes, self._counted_bytes.get(index, 0))
        else:
            counted = 0
        self._track_totals[index] = total
        self._counted_bytes[index] = counted

    def _on_source(self, job: _Job, update: jobevents.SourceUpdate) -> None:
        with self._lock:
            if job is self._job:
                row = asdict(update)
                self._source_states[update.source] = row
                self._emit({"type": "source", **row})

    def _on_progress(self, job: _Job, progress: pipeline.JobProgress) -> None:
        """El avance nunca escribe en la bitácora: solo actualiza su sitio."""
        with self._lock:
            if job is not self._job:
                return
            labels = STAGE_LABELS_AUDIO if job.mp3 else STAGE_LABELS_VIDEO
            self._progress = {
                "stage": progress.stage,
                "label": labels.get(progress.stage, STAGE_LABEL_OTHER),
                "fraction": progress.fraction,
                "speed": progress.speed,
                "eta": progress.eta if math.isfinite(progress.eta) else None,
                "bytes_done": sum(self._counted_bytes.values()),
                "message": progress.message,
            }
            self._taskbar.set_value(progress.fraction)
            self._emit({"type": "progress", **self._progress})

    # --- Fin de un trabajo --------------------------------------------------------

    def _leave_job(self, job: _Job, state: str, taskbar_state: str) -> bool:
        """Deja el trabajo y el estado nuevo; `False` si ya no era el vigente."""
        if job is not self._job:
            return False
        job.stop.set()
        self._final_elapsed = self._elapsed()
        self._release_dialogs(job)
        self._mask_stored_rows()
        self._job = None
        self._state = state
        self._taskbar.set_state(taskbar_state)
        self._emit_probe()
        return True

    def _mask_stored_rows(self) -> None:
        """Enmascara lo guardado mientras la contraseña del trabajo aún se conoce."""
        self._tracks = self._mask(self._tracks)
        self._source_states = self._mask(self._source_states)
        self._progress = self._mask(self._progress)

    def _job_finished(self, job: _Job, paths: list[Path]) -> None:
        files = self._summary_files(paths) if job.kind != KIND_MUSIC else []
        with self._lock:
            if job is not self._job:
                return
            missing = self._mask(self._missing_tracks(job, paths))
            self._leave_job(
                job, STATE_FINISHED, TASKBAR_WARNING if missing else TASKBAR_DONE
            )
            total = job.total or len(paths)
            self._taskbar.set_value(min(1.0, len(paths) / total) if total else 1.0)
            self._emit_summary(job, paths, missing, files)
            self._record_history(job, paths)
            self._emit_seen_for_field()
            self._start_retries()
            level = LEVEL_WARN if missing else LEVEL_OK
            self._log(
                _final_message(paths, job.kind == KIND_MUSIC, len(missing)), level
            )
            self._emit_state()
            if self._closing:
                return
            self._notify(self._finished_notice(job, paths))
            if self._config.play_sound_when_done:
                self._play_done_sound()
            if not self._start_next() and self._config.close_when_done:
                self._emit({"type": "close"})

    def _job_failed(self, job: _Job, message: str) -> None:
        with self._lock:
            message = self._mask(message)
            if not self._leave_job(job, STATE_FAILED, TASKBAR_ERROR):
                return
            advice = errors.explain(message)
            site = cookies.site_for(job.url)
            site_key = (
                site.key if site is not None
                else (urlsplit(job.url).hostname or "")
            )
            login = site_key if advice.action == "login" else ""
            self._stop_open_rows()
            self._log(f"Error: {message}", LEVEL_ERROR)
            self._failed_pending = (
                job.url,
                job.scope,
                job.section_from,
                job.section_to,
                advice.action,
                site_key,
            )
            self._summary = {
                "kind": job.kind,
                "title": job.title,
                "done": 0,
                "total": job.total,
                "failed": [],
                "format": "",
                "folder": "",
                "elapsed": self._final_elapsed,
                "text": advice.text,
                "hint": advice.hint,
                "action": advice.action,
                "detail": _last_detail(message),
                "login": login,
                "files": [],
            }
            self._summary_paths = []
            self._emit({"type": "summary", **self._summary})
            self._emit_state()
            self._start_retries()
            self._notify(self._failed_notice(job, advice))
            if not self._closing:
                self._start_next()

    def _job_cancelled(self, job: _Job) -> None:
        with self._lock:
            if not self._leave_job(job, STATE_CANCELLED, TASKBAR_CANCELLED):
                return
            self._pending.clear()
            self._log(CANCELLED_MESSAGE, LEVEL_WARN)
            self._emit_state()
            self._start_retries()

    def _missing_tracks(self, job: _Job, paths: list[Path]) -> list[dict[str, Any]]:
        """Una entrada por pista que falta, cada una con su motivo.

        Faltan `total - hechas`, digan lo que digan las filas: a las fallidas o saltadas
        se suman las que no llegaron a acabar y, si no hay fila, una entrada sin datos.
        """
        rows = [self._tracks[i] for i in sorted(self._tracks)]
        declared = [row for row in rows if row["phase"] in _MISSING_PHASES]
        unfinished = [
            row
            for row in rows
            if row["phase"] != jobevents.PHASE_DONE and row["phase"] not in _MISSING_PHASES
        ]
        gap = max(0, job.total - len(paths) - len(declared))
        picked = declared + unfinished[:gap]
        missing = [
            {
                "number": row["number"],
                "title": row["title"],
                "phase": row["phase"],
                "source": row["source"],
                "reason": self._missing_reason(row),
            }
            for row in sorted(picked, key=lambda row: row["index"])
        ]
        for _ in range(gap - len(unfinished)):
            missing.append(
                {
                    "number": 0,
                    "title": UNKNOWN_TRACK_TITLE,
                    "phase": jobevents.PHASE_FAILED,
                    "source": "",
                    "reason": FAILED_NO_REASON,
                }
            )
        return missing

    def _summary_files(self, paths: list[Path]) -> list[dict[str, Any]]:
        """Ficha de cada fichero terminado; el sondeo se hace fuera del cerrojo."""
        files = []
        for index, path in enumerate(paths[:SUMMARY_FILES_MAX]):
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            try:
                info = converter.probe_media(path)
            except converter.ConversionError as exc:
                self._log(
                    f"No se pudo inspeccionar «{path.name}»: {exc}", LEVEL_WARN
                )
                info = None
            files.append(
                {
                    "index": index,
                    "name": path.name,
                    "size": size,
                    "width": info.width if info is not None else 0,
                    "height": info.height if info is not None else 0,
                    "duration": info.duration if info is not None else 0.0,
                    "video_codec": info.video_codec if info is not None else "",
                    "audio_codec": info.audio_codec if info is not None else "",
                }
            )
        return files

    @staticmethod
    def _finished_notice(job: _Job, paths: list[Path]) -> str:
        """Texto del aviso de Windows al terminar."""
        title = job.title or job.url
        if job.kind == KIND_MUSIC:
            total = job.total or len(paths)
            return f"«{title}»: {len(paths)}/{total} pistas"
        if len(paths) > 1:
            return f"«{title}»: {len(paths)} ficheros listos"
        return f"«{title}» listo"

    @staticmethod
    def _failed_notice(job: _Job, advice: errors.Advice) -> str:
        """Texto del aviso de Windows cuando el trabajo falla."""
        return f"No se pudo bajar «{job.title or job.url}»: {advice.text}"

    def _notify(self, text: str) -> None:
        """Aviso de Windows si está activado y la ventana no tiene el foco."""
        if not self._config.notify_when_done:
            return
        try:
            active = self._native.active()
        except Exception as exc:
            self._log(NOTIFY_CHECK_FAILED.format(error=exc), LEVEL_WARN)
            return
        if active:
            return
        try:
            self._native.notify(NOTIFY_TITLE, text)
        except Exception as exc:
            self._log(NOTIFY_FAILED.format(error=exc), LEVEL_WARN)

    def _emit_summary(
        self,
        job: _Job,
        paths: list[Path],
        failed: list[dict[str, Any]],
        files: list[dict[str, Any]] | None = None,
    ) -> None:
        """Resumen final; `failed` son las pistas que faltan."""
        self._summary_paths = list(paths) if files else []
        self._summary = {
            "kind": job.kind,
            "title": job.title,
            "done": len(paths),
            "total": job.total or len(paths),
            "failed": failed,
            "format": _files_summary(paths),
            "folder": str(paths[0].parent) if paths else "",
            "elapsed": self._final_elapsed,
            "text": f"incompleto, faltan {len(failed)}" if failed else "terminado",
            "hint": "",
            "action": "",
            "detail": "",
            "files": files or [],
        }
        self._emit({"type": "summary", **self._summary})

    @staticmethod
    def _missing_reason(row: dict[str, Any]) -> str:
        if row["phase"] == jobevents.PHASE_SKIPPED:
            return REVIEW_SKIPPED_REASON
        return row["error"] or FAILED_NO_REASON

    def _play_done_sound(self) -> None:
        """Suena un aviso del sistema; sin sonido, solo queda dicho en la bitácora."""
        try:
            import winsound

            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except (ImportError, OSError, RuntimeError) as exc:
            self._log(f"No se pudo hacer sonar el aviso: {exc}.", LEVEL_WARN)

    def _start_next(self) -> bool:
        """Arranca la siguiente pendiente; una URL que no vale no bloquea la cola."""
        while self._pending:
            url, scope, section_from, section_to = self._pending.pop(0)
            if "error" not in self._start(
                url, scope, section_from, section_to, announce=False
            ):
                return True
            self._log(f"No se pudo iniciar {url}; se pasa a la siguiente.", LEVEL_WARN)
        self._emit_state()
        return False

    # --- Diálogos -----------------------------------------------------------------

    def _open_dialog(
        self,
        job: _Job,
        kind: str,
        data: dict[str, Any],
        cancel_value: Any,
        on_answer: Callable[[_Dialog, Any], dict[str, Any]],
        subject: Any = None,
        cover: Path | None = None,
    ) -> _Dialog:
        dialog = _Dialog(
            id=self._next_dialog_id,
            kind=kind,
            job=job,
            data=data,
            cancel_value=cancel_value,
            on_answer=on_answer,
            subject=subject,
            cover=cover,
        )
        self._next_dialog_id += 1
        self._dialogs.append(dialog)
        if kind != DIALOG_WELCOME or self._state != STATE_RUNNING:
            self._taskbar.set_paused()
        self._emit({"type": "dialog", "id": dialog.id, "kind": kind, "data": data})
        return dialog

    def _close_dialog(self, dialog: _Dialog, value: Any) -> None:
        """Cierra el diálogo y libera, lo último, al hilo que espera."""
        if dialog.closed:
            return
        dialog.closed = True
        dialog.value = value
        self._dialogs.remove(dialog)
        self._emit({"type": "dialog_close", "id": dialog.id})
        if not self._dialogs and self._state == STATE_RUNNING:
            self._taskbar.set_state(TASKBAR_RUNNING)
        dialog.event.set()

    def _release_dialogs(self, job: _Job) -> None:
        for dialog in [d for d in self._dialogs if d.job is job]:
            self._close_dialog(dialog, dialog.cancel_value)

    def _update_dialog(self, dialog: _Dialog, data: dict[str, Any]) -> None:
        dialog.data.update(data)
        self._emit({"type": "dialog_update", "id": dialog.id, "data": data})

    @_guarded
    def resend_dialogs(self) -> dict[str, Any]:
        """Reenvía los diálogos abiertos: su evento pudo perderse en una entrega fallida."""
        with self._lock:
            for dialog in self._dialogs:
                self._emit(
                    {
                        "type": "dialog",
                        "id": dialog.id,
                        "kind": dialog.kind,
                        "data": dialog.data,
                    }
                )
        return OK

    def _reject_dialog(
        self, dialog: _Dialog, message: str, field_name: str
    ) -> dict[str, Any]:
        self._update_dialog(dialog, {"error": message, "field": field_name})
        return {"error": message}

    def _dialog_by_id(self, dialog_id: object) -> _Dialog | None:
        for dialog in self._dialogs:
            if dialog.id == dialog_id:
                return dialog
        return None

    def _is_stale(self, job: _Job) -> bool:
        return (job is not self._job and job is not self._retry_job) or job.cancel.is_set()

    def _cover_uri(self, path: Path | None) -> str | None:
        """Carátula como ``data:`` URI; si no se puede leer, se avisa y va sin ella."""
        if path is None:
            return None
        try:
            return _data_uri(path)
        except OSError as exc:
            self._log(f"No se pudo leer la portada: {exc}.", LEVEL_WARN)
            return None

    @_guarded
    def answer(self, dialog_id: object, value: Any) -> dict[str, Any]:
        """Respuesta de la vista a un diálogo abierto."""
        with self._lock:
            dialog = self._dialog_by_id(dialog_id)
            if dialog is None:
                return {"error": DIALOG_CLOSED_MESSAGE}
            if dialog.busy:
                return {"error": DIALOG_BUSY_MESSAGE}
            try:
                return dialog.on_answer(dialog, value)
            except _BadAnswer:
                return {"error": BAD_ANSWER_MESSAGE}

    # --- Artista ------------------------------------------------------------------

    def _choose_artist(
        self, job: _Job, candidates: list[tuple[str, int]]
    ) -> str | None:
        with self._lock:
            if self._is_stale(job):
                return None
            self._log(ARTIST_OPEN_MESSAGE, LEVEL_INFO)
            data = {
                "intro": ARTIST_INTRO,
                "help": ARTIST_HELP_MESSAGE,
                "candidates": [_artist_option(n, c) for n, c in candidates],
            }
            dialog = self._open_dialog(job, "artist", data, None, self._answer_artist)
        dialog.event.wait()
        return dialog.value

    def _answer_artist(self, dialog: _Dialog, value: Any) -> dict[str, Any]:
        if value is None:
            self._cancel_job(dialog.job)
            return OK
        name = value.strip() if isinstance(value, str) else ""
        if not name:
            return self._reject_dialog(dialog, ARTIST_ERROR_MESSAGE, "artist")
        self._log(f"Artista del álbum: {name}.", LEVEL_INFO)
        self._close_dialog(dialog, name)
        return OK

    # --- Álbum --------------------------------------------------------------------

    def _confirm_album(
        self, job: _Job, proposal: music_job.AlbumProposal
    ) -> release.ReleaseChoice | None:
        with self._lock:
            if self._is_stale(job):
                return None
            self._log(ALBUM_OPEN_MESSAGE, LEVEL_INFO)
            dialog = self._open_dialog(
                job,
                "album",
                self._album_data(proposal),
                None,
                self._answer_album,
                subject=proposal,
            )
        dialog.event.wait()
        return dialog.value

    def _album_data(self, proposal: music_job.AlbumProposal) -> dict[str, Any]:
        choice = proposal.choice
        count = len(proposal.release.tracks)
        service = SERVICE_LABELS[proposal.release.service]
        return {
            "artist": choice.artist,
            "album": choice.album,
            "year": choice.year,
            "folder": _folder_name(choice.artist, choice.album, choice.year),
            "footer": f"{service} · {_count_word(count, 'pista', 'pistas')}",
            "warning": ALBUM_WARNING_MESSAGE if len(proposal.candidates) > 1 else "",
            "candidates": [_artist_option(n, c) for n, c in proposal.candidates],
            "cover": self._cover_uri(proposal.cover_preview),
        }

    def _answer_album(self, dialog: _Dialog, value: Any) -> dict[str, Any]:
        if value is None:
            self._cancel_job(dialog.job)
            return OK
        fields = _text_fields(value, ("artist", "album", "year"))
        if fields is None:
            raise _BadAnswer
        artist, name, year = fields["artist"], fields["album"], fields["year"]
        if value.get("preview"):
            self._update_dialog(dialog, {"folder": _folder_name(artist, name, year)})
            return OK
        if not artist:
            return self._reject_dialog(dialog, ALBUM_ERROR_ARTIST, "artist")
        if not name:
            return self._reject_dialog(dialog, ALBUM_ERROR_NAME, "album")
        if not _year_is_valid(year):
            return self._reject_dialog(dialog, ALBUM_ERROR_YEAR, "year")
        self._log(f"Álbum: {artist} — {name}{_year_suffix(year)}.", LEVEL_INFO)
        self._retitle(
            dialog.job,
            f"{artist} — {name}{_year_suffix(year)}",
            len(dialog.subject.release.tracks),
        )
        self._remember_music(
            dialog.job,
            dialog.subject.release,
            release.ReleaseChoice(artist, name, year),
            None,
        )
        self._close_dialog(dialog, release.ReleaseChoice(artist, name, year))
        return OK

    def _retitle(self, job: _Job, title: str, total: int) -> None:
        job.titled = True
        job.title = title
        job.total = total
        self._emit_job(job)

    # --- Playlist -----------------------------------------------------------------

    def _confirm_playlist(
        self, job: _Job, proposal: music_job.PlaylistProposal
    ) -> music_job.PlaylistReply | None:
        with self._lock:
            if self._is_stale(job):
                return None
            self._log(PLAYLIST_OPEN_MESSAGE, LEVEL_INFO)
            dialog = self._open_dialog(
                job,
                "playlist",
                self._playlist_data(proposal),
                None,
                self._answer_playlist,
                subject=proposal,
                cover=proposal.cover,
            )
        dialog.event.wait()
        return dialog.value

    def _playlist_data(self, proposal: music_job.PlaylistProposal) -> dict[str, Any]:
        choice = proposal.choice
        count = len(proposal.release.tracks)
        total = proposal.declared_total
        warning = ""
        if count < total:
            warning = (
                f"Spotify solo dio {count} de las {total} pistas de la playlist; "
                f"se bajarán esas {count}."
            )
        return {
            "name": choice.album,
            "year": choice.year,
            "artist": choice.artist,
            "folder": _folder_name(choice.artist, choice.album, choice.year),
            "name_hint": PLAYLIST_NAME_HINT,
            "flac_note": PLAYLIST_FLAC_NOTE,
            "info": (
                f"{_count_word(count, 'pista', 'pistas')}. Cada pista conserva su "
                "artista en la etiqueta Artista;\nse numeran por el orden de la playlist."
            ),
            "warning": warning,
            "choose_label": PLAYLIST_CHOOSE_LABEL,
            "cover": self._cover_uri(proposal.cover_preview),
        }

    def _answer_playlist(self, dialog: _Dialog, value: Any) -> dict[str, Any]:
        if value is None:
            self._cancel_job(dialog.job)
            return OK
        fields = _text_fields(value, ("name", "year", "artist"))
        if fields is None:
            raise _BadAnswer
        name, year, artist = fields["name"], fields["year"], fields["artist"]
        if value.get("preview"):
            self._update_dialog(dialog, {"folder": _folder_name(artist, name, year)})
            return OK
        if not name:
            return self._reject_dialog(dialog, PLAYLIST_ERROR_NAME, "name")
        if not _year_is_valid(year):
            return self._reject_dialog(dialog, ALBUM_ERROR_YEAR, "year")
        if not artist:
            return self._reject_dialog(dialog, PLAYLIST_ERROR_ARTIST, "artist")
        count = len(dialog.subject.release.tracks)
        tracks = _count_word(count, "pista", "pistas")
        self._log(f"Playlist: {name}{_year_suffix(year)}, {tracks}.", LEVEL_INFO)
        self._retitle(dialog.job, f"{name}{_year_suffix(year)}", count)
        reply = music_job.PlaylistReply(
            release.ReleaseChoice(artist, name, year), dialog.cover
        )
        self._remember_music(
            dialog.job,
            dialog.subject.release,
            reply.choice,
            reply.cover,
        )
        self._close_dialog(dialog, reply)
        return OK

    @_guarded
    def choose_image(self, dialog_id: object) -> dict[str, Any]:
        """Elige carátula con el diálogo nativo y prepara su vista previa en un hilo."""
        with self._lock:
            dialog = self._dialog_by_id(dialog_id)
            if dialog is None or dialog.kind != "playlist":
                return {"error": PLAYLIST_NOT_OPEN}
            if dialog.busy:
                return {"error": DIALOG_BUSY_MESSAGE}
        selected = self._native.image()
        if not selected:
            return OK
        with self._lock:
            if dialog.closed:
                return {"error": DIALOG_CLOSED_MESSAGE}
            if dialog.busy:
                return {"error": DIALOG_BUSY_MESSAGE}
            dialog.busy = True
            self._update_dialog(
                dialog, {"loading": True, "choose_label": PLAYLIST_CHOOSE_LOADING}
            )
        threading.Thread(
            target=self._make_preview, args=(dialog, Path(selected)), daemon=True
        ).start()
        return OK

    def _make_preview(self, dialog: _Dialog, source: Path) -> None:
        """Hilo: genera el PNG de la vista previa; un resultado tardío se tira."""
        uri = error = None
        with tempfile.TemporaryDirectory(
            prefix="joseante_caratula_", ignore_cleanup_errors=True
        ) as folder:
            dest = Path(folder) / PLAYLIST_PREVIEW_FILE
            try:
                uri = _data_uri(converter.make_cover_preview(source, dest))
            except (converter.ConversionError, OSError) as exc:
                error = str(exc)
        with self._lock:
            if not dialog.closed:
                self._apply_preview(dialog, source, uri, error)

    def _apply_preview(
        self, dialog: _Dialog, source: Path, uri: str | None, error: str | None
    ) -> None:
        """Cambia la carátula; si algo falla, se queda la anterior y lo dice."""
        dialog.busy = False
        update: dict[str, Any] = {
            "loading": False,
            "choose_label": PLAYLIST_CHOOSE_LABEL,
        }
        if uri is not None:
            dialog.cover = source
            update["cover"] = uri
        else:
            message = f"No se pudo usar esa imagen: {error}."
            self._log(message, LEVEL_ERROR)
            update["error"] = message
        self._update_dialog(dialog, update)

    # --- Cola de Soulseek ---------------------------------------------------------

    def _queue_choice(self, job: _Job, tracks: list[music_job.QueuedTrack]) -> str:
        with self._lock:
            if self._is_stale(job):
                return music_job.QUEUE_WAIT
            auto_seconds = self._config.soulseek_queue_auto
            dialog = self._open_dialog(
                job,
                "queue",
                self._queue_data(tracks, auto_seconds, time.time()),
                music_job.QUEUE_WAIT,
                self._answer_queue,
            )
        if auto_seconds > 0:
            answered = dialog.event.wait(auto_seconds)
        else:
            dialog.event.wait()
            answered = True
        if not answered:
            with self._lock:
                if not dialog.closed:
                    if self._is_stale(job):
                        self._close_dialog(dialog, dialog.cancel_value)
                    else:
                        self._log(
                            QUEUE_NO_ANSWER.format(seconds=auto_seconds), LEVEL_INFO
                        )
                        self._close_dialog(dialog, music_job.QUEUE_USE_ALTERNATIVE)
        return dialog.value

    @staticmethod
    def _queue_data(
        tracks: list[music_job.QueuedTrack], auto_seconds: int, opened_at: float
    ) -> dict[str, Any]:
        """Pista, usuario, puesto real o cola anunciada, alternativa y plazo."""
        count = len(tracks)
        verb = "no bajará" if count == 1 else "no bajarán"
        return {
            "header": f"{_count_word(count, 'pista', 'pistas')} {verb} de inmediato",
            "wait_value": music_job.QUEUE_WAIT,
            "wait_label": QUEUE_WAIT_LABEL,
            "alternative_value": music_job.QUEUE_USE_ALTERNATIVE,
            "alternative_label": QUEUE_ALTERNATIVE_LABEL,
            "auto_seconds": auto_seconds,
            "auto_value": music_job.QUEUE_USE_ALTERNATIVE,
            "opened_at": opened_at,
            "tracks": [
                {
                    "number": track.index,
                    "title": track.title,
                    "user": track.user,
                    "position": (
                        f"puesto {track.place}"
                        if track.place >= 0
                        else f"cola anunciada {track.queue}"
                    ),
                    "alternative": (
                        f"{trackmatch.SOURCE_LABELS[track.alternative.candidate.source]}"
                        " · "
                        + _absolute_time(
                            track.alternative.candidate.duration,
                            track.alternative.duration_diff,
                        )
                    ),
                }
                for track in tracks
            ],
        }

    def _answer_queue(self, dialog: _Dialog, value: Any) -> dict[str, Any]:
        """Esc equivale a esperar: es la opción que no retira nada."""
        choice = music_job.QUEUE_WAIT if value is None else value
        if choice == music_job.QUEUE_WAIT:
            self._log("Cola de Soulseek: se espera.", LEVEL_INFO)
        elif choice == music_job.QUEUE_USE_ALTERNATIVE:
            self._log("Cola de Soulseek: se usa la alternativa.", LEVEL_INFO)
        else:
            raise _BadAnswer
        self._close_dialog(dialog, choice)
        return OK

    # --- Revisión -----------------------------------------------------------------

    def _review_tracks(
        self, job: _Job, items: list[music_job.ReviewItem]
    ) -> list[music_job.ReviewDecision] | None:
        with self._lock:
            if self._is_stale(job):
                return None
            dialog = self._open_dialog(
                job,
                "review",
                self._review_data(items),
                None,
                self._answer_review,
                subject=items,
            )
        dialog.event.wait()
        return dialog.value

    def _listen_text(self) -> str:
        return REVIEW_BUTTON_LISTEN if self._player.available() else REVIEW_BUTTON_BROWSER

    def _review_data(self, items: list[music_job.ReviewItem]) -> dict[str, Any]:
        count = len(items)
        return {
            "header": (
                "1 pista necesita revisión"
                if count == 1
                else f"{count} pistas necesitan revisión"
            ),
            "explanation": (
                REVIEW_EXPLANATION
                if self._player.available()
                else REVIEW_EXPLANATION_NO_FFPLAY
            ),
            "skip_all_label": "Saltar" if count == 1 else "Saltar todas",
            "items": [self._review_row(item) for item in items],
        }

    def _review_row(self, item: music_job.ReviewItem) -> dict[str, Any]:
        preselected = bool(item.matches) and item.reason in (
            music_job.REVIEW_DOUBT,
            music_job.REVIEW_FAILED,
        )
        has_preview = bool(item.track.preview_url)
        return {
            "index": item.index,
            "total": item.total,
            "title": item.track.title,
            "artist": item.artist,
            "duration": (
                _format_clock(item.track.duration) if item.track.duration > 0 else ""
            ),
            "reason": item.reason,
            "reason_label": REVIEW_REASON_LABELS[item.reason],
            "selected": 0 if preselected else None,
            "skip": not preselected,
            "original_label": (
                REVIEW_BUTTON_ORIGINAL if has_preview else REVIEW_BUTTON_NO_PREVIEW
            ),
            "original_enabled": has_preview and self._player.available(),
            "listen_label": self._listen_text(),
            "matches": [self._review_match(m, item) for m in item.matches],
            "message": self._review_message(item),
            "link_hint": (
                REVIEW_HINT_WITH_MATCHES if item.matches else REVIEW_HINT_WITHOUT_MATCHES
            ),
        }

    def _review_match(
        self, match: trackmatch.Match, item: music_job.ReviewItem
    ) -> dict[str, Any]:
        candidate = match.candidate
        is_soulseek = candidate.source == trackmatch.SOURCE_SOULSEEK
        return {
            "label": _candidate_label(candidate, item.track.duration),
            "listenable": not is_soulseek,
            "listen_label": REVIEW_BUTTON_NO_LISTEN if is_soulseek else self._listen_text(),
            "note": (
                REVIEW_SOULSEEK_NOTE.format(title=candidate.title) if is_soulseek else ""
            ),
        }

    @staticmethod
    def _review_message(item: music_job.ReviewItem) -> str:
        if not item.matches:
            return REVIEW_NO_MATCHES
        if item.reason == music_job.REVIEW_FAILED and item.detail:
            return f"Último error: {item.detail}"
        return ""

    def _answer_review(self, dialog: _Dialog, value: Any) -> dict[str, Any]:
        """``None`` salta todas sin cancelar el trabajo; si no, una decisión por fila."""
        if value is None:
            self._finish_review(dialog, None)
            return OK
        picks = self._parse_review(dialog.subject, value)
        unchosen = [
            item.index
            for item, skip, candidate, link in picks
            if not skip and not link and candidate is None
        ]
        if unchosen:
            errors = [{"index": i, "text": REVIEW_NO_CHOICE} for i in unchosen]
            self._update_dialog(dialog, {"errors": errors})
            return {"error": REVIEW_NO_CHOICE}
        if not any(link and not skip for _item, skip, _candidate, link in picks):
            self._finish_review(dialog, self._decisions(picks, {}))
            return OK
        dialog.busy = True
        self._update_dialog(dialog, {"checking": True, "summary": REVIEW_CHECKING})
        threading.Thread(
            target=self._check_links, args=(dialog, picks), daemon=True
        ).start()
        return OK

    @staticmethod
    def _parse_review(
        items: list[music_job.ReviewItem], value: object
    ) -> list[tuple[music_job.ReviewItem, bool, trackmatch.Candidate | None, str]]:
        """Una tupla por pista: elemento, saltar, candidato elegido y enlace."""
        if not isinstance(value, list) or len(value) != len(items):
            raise _BadAnswer
        rows = {row.get("index"): row for row in value if isinstance(row, dict)}
        picks = []
        for item in items:
            row = rows.get(item.index)
            if row is None or not isinstance(row.get("link", ""), str):
                raise _BadAnswer
            skip = bool(row.get("skip"))
            chosen = None
            if not skip and row.get("candidate") is not None:
                position = row["candidate"]
                valid = isinstance(position, int) and not isinstance(position, bool)
                if not valid or not 0 <= position < len(item.matches):
                    raise _BadAnswer
                chosen = item.matches[position].candidate
            picks.append((item, skip, chosen, row.get("link", "").strip()))
        return picks

    def _check_links(self, dialog: _Dialog, picks: list[tuple]) -> None:
        """Hilo: convierte los enlaces pegados; un fallo marca su fila, no se atasca."""
        pasted: dict[int, trackmatch.Candidate] = {}
        errors = []
        for item, skip, _candidate, link in picks:
            if skip or not link:
                continue
            try:
                pasted[item.index] = finder.candidate_from_url(link)
            except Exception as exc:  # cualquier fallo es un error de esa fila
                errors.append({"index": item.index, "text": str(exc)})
        with self._lock:
            if dialog.closed:
                return
            dialog.busy = False
            if errors:
                self._update_dialog(dialog, {"checking": False, "errors": errors})
            else:
                self._finish_review(dialog, self._decisions(picks, pasted))

    @staticmethod
    def _decisions(
        picks: list[tuple], pasted: dict[int, trackmatch.Candidate]
    ) -> list[music_job.ReviewDecision]:
        """Una decisión por pista, en orden; el enlace manda sobre la opción."""
        return [
            music_job.ReviewDecision(
                index=item.index,
                candidate=None if skip else pasted.get(item.index, candidate),
            )
            for item, skip, candidate, _link in picks
        ]

    def _finish_review(
        self, dialog: _Dialog, decisions: list[music_job.ReviewDecision] | None
    ) -> None:
        self._player.stop()
        self._log_review_result(dialog.subject, decisions)
        self._close_dialog(dialog, decisions)

    def _log_review_result(
        self,
        items: list[music_job.ReviewItem],
        decisions: list[music_job.ReviewDecision] | None,
    ) -> None:
        if decisions is None:
            text = (
                "Revisión: se salta la pista."
                if len(items) == 1
                else "Revisión: se saltan todas las pistas."
            )
            self._log(text, LEVEL_WARN)
            return
        to_download = sum(1 for d in decisions if d.candidate is not None)
        skipped = _count_word(len(items) - to_download, "saltada", "saltadas")
        self._log(f"Revisión: {to_download} para descargar, {skipped}.", LEVEL_INFO)

    # --- Reproductor --------------------------------------------------------------

    def _open_review(self) -> _Dialog | None:
        for dialog in self._dialogs:
            if dialog.kind == "review":
                return dialog
        return None

    @_guarded
    def stop_player(self) -> dict[str, Any]:
        """Para lo que suene."""
        self._player.stop()
        return OK

    @_guarded
    def play(
        self, kind: str, track_index: object, candidate_index: object
    ) -> dict[str, Any]:
        """Escucha la original, una opción o, con `kind` ``link``, el enlace pegado.

        Con ``link``, `candidate_index` trae el texto del enlace. Pulsar otra vez lo
        que suena lo para. Sin ffplay, una opción se abre en el navegador.
        """
        with self._lock:
            dialog = self._open_review()
            if dialog is None:
                return {"error": PLAY_NO_REVIEW}
            item = next(
                (i for i in dialog.subject if i.index == track_index), None
            )
            target = self._play_target(kind, item, candidate_index)
            if target is None:
                return {"error": PLAY_NOT_AVAILABLE}
            url, direct = target
            token_kind = PLAY_KIND_ORIGINAL if kind == PLAY_KIND_ORIGINAL else PLAY_KIND_CHOICE
            token = f"{item.index}:{token_kind}"
            if not self._player.available():
                return self._play_without_ffplay(kind, item, candidate_index, url)
            if self._player.current == token:
                self._player.stop()
                return OK
            self._player.play(token, url, direct=direct)
            return OK

    @staticmethod
    def _play_target(
        kind: str, item: music_job.ReviewItem | None, candidate_index: object
    ) -> tuple[str, bool] | None:
        """URL que hay que abrir y si es directa; ``None`` si no se puede escuchar."""
        if item is None:
            return None
        if kind == PLAY_KIND_ORIGINAL:
            return (item.track.preview_url, True) if item.track.preview_url else None
        if kind == PLAY_KIND_LINK:
            link = candidate_index.strip() if isinstance(candidate_index, str) else ""
            return (link, False) if link else None
        if kind != PLAY_KIND_CHOICE:
            return None
        valid = isinstance(candidate_index, int) and not isinstance(candidate_index, bool)
        if not valid or not 0 <= candidate_index < len(item.matches):
            return None
        candidate = item.matches[candidate_index].candidate
        if candidate.source == trackmatch.SOURCE_SOULSEEK:
            return None
        if candidate.stream_url:
            return (candidate.stream_url, True)
        return (candidate.url, False)

    @staticmethod
    def _play_without_ffplay(
        kind: str, item: music_job.ReviewItem, candidate_index: object, url: str
    ) -> dict[str, Any]:
        if kind == PLAY_KIND_ORIGINAL:
            return {"error": PLAY_NOT_AVAILABLE}
        if kind == PLAY_KIND_CHOICE:
            url = item.matches[candidate_index].candidate.url
        if not _is_browser_url(url):
            return {"error": PLAY_NOT_AVAILABLE}
        webbrowser.open(url)
        return OK

    @_guarded
    def on_player_state(self, token: str, state: str, detail: str) -> dict[str, Any]:
        """Estado del reproductor, para la fila de la revisión abierta."""
        index_text, _, kind = token.rpartition(":")
        with self._lock:
            dialog = self._open_review()
            if dialog is None or not index_text.isdigit():
                return OK
            track_index = int(index_text)
            if all(item.index != track_index for item in dialog.subject):
                return OK
            playing = {
                player_module.STATE_LOADING: REVIEW_BUTTON_LOADING,
                player_module.STATE_PLAYING: REVIEW_BUTTON_STOP,
            }.get(state)
            rest = (
                REVIEW_BUTTON_ORIGINAL
                if kind == PLAY_KIND_ORIGINAL
                else self._listen_text()
            )
            self._update_dialog(
                dialog,
                {
                    "player": {
                        "track_index": track_index,
                        "kind": kind,
                        "state": state,
                        "label": playing or rest,
                        "error": detail if state == player_module.STATE_ERROR else "",
                    }
                },
            )
            return OK

    # --- Probar la cuenta de Soulseek ---------------------------------------------

    def _probe_payload(self) -> dict[str, Any]:
        blocked = (
            self._job is not None
            or self._probing
            or self._soulseek_settings() is None
        )
        return {
            "state": self._probe_state,
            "text": self._probe_text,
            "enabled": not blocked,
        }

    def _emit_probe(self) -> None:
        self._emit({"type": "soulseek_test", **self._probe_payload()})

    @_guarded
    def test_soulseek(self) -> dict[str, Any]:
        """Lanza ``soulseek.test_account`` en un hilo; nunca con un trabajo en marcha."""
        with self._lock:
            if self._job is not None:
                return {"error": PROBE_BLOCKED_BY_JOB}
            if self._probing:
                return {"error": PROBE_ALREADY_RUNNING}
            self._save()
            settings = self._soulseek_settings()
            if settings is None:
                return {"error": PROBE_NO_ACCOUNT}
            self._probe_id += 1
            self._probing = True
            self._probe_state = PROBE_STATE_BUSY
            self._probe_text = PROBE_RUNNING
            self._emit_probe()
            threading.Thread(
                target=self._run_probe, args=(settings, self._probe_id), daemon=True
            ).start()
            return OK

    def _run_probe(self, settings: soulseek.SoulseekSettings, probe_id: int) -> None:
        """Hilo de la prueba; un resultado de una cuenta ya cambiada se tira."""
        error = None
        try:
            soulseek.test_account(settings)
        except Exception as exc:  # red de seguridad: no se queda en "Probando…"
            error = str(exc) or type(exc).__name__
        with self._lock:
            if probe_id != self._probe_id:
                return
            self._probing = False
            if error is None:
                self._probe_state = PROBE_STATE_OK
                self._probe_text = f"✓ Conectado como {settings.user}."
            else:
                self._probe_state = PROBE_STATE_ERROR
                self._probe_text = f"✗ Error: {error}"
                self._log(f"Soulseek: {error}", LEVEL_ERROR, LOG_SOURCE_SOULSEEK)
            self._emit_probe()
