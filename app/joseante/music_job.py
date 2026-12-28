"""Orquestación de la descarga de una canción, un álbum o una playlist.

Lee los metadatos de Spotify o Bandcamp, baja la portada, pide confirmación de los
datos comunes (artista, álbum, año, portada), busca el audio de cada pista sin
escucha propia en varias fuentes con `finder`, lo descarga y deja ficheros
etiquetados: MP3, o FLAC si viene así de Soulseek. Las pistas dudosas o que faltan
se ofrecen al usuario en una revisión final. Si una pista de Soulseek no va a bajar
de inmediato y hay alternativa en otra fuente, el usuario decide una sola vez.
"""

import functools
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from itertools import count
from pathlib import Path
from typing import Any, Callable, Iterator

from . import (
    album,
    bandcamp,
    carriles,
    converter,
    cookies,
    downloader,
    finder,
    release,
    slsk_batch,
    soulseek,
    soundcloud,
    spotify,
    trackmatch,
    web,
    ytmusic,
)
from .album import TrackTags
from .finder import Resolution
from .jobevents import (
    PHASE_CONNECTING,
    PHASE_CONVERTING,
    PHASE_DONE,
    PHASE_DOWNLOADING,
    PHASE_FAILED,
    PHASE_PENDING,
    PHASE_QUEUED,
    PHASE_REVIEW,
    PHASE_SKIPPED,
    PHASE_TAGGING,
    SourceCallback,
    TrackCallback,
    TrackUpdate,
)
from .pipeline import JobError, JobProgress, JobProgressCallback, unique_destination
from .progress import StageProgress
from .release import KIND_ALBUM, KIND_PLAYLIST, Release, ReleaseChoice, ReleaseTrack
from .soulseek import SoulseekSettings, TransferState
from .trackmatch import (
    SOURCE_LABELS,
    SOURCE_SOULSEEK,
    Candidate,
    Match,
)

DOWNLOAD_WEIGHT = 0.7     # parte de cada pista que corresponde a obtener el audio
CONVERT_WEIGHT = 0.3      # parte que corresponde a convertir/etiquetar
WORK_DIR_PREFIX = ".joseante-"   # carpeta temporal dentro de la carpeta destino
SEARCH_WEIGHT = 0.1       # parte del progreso global que ocupa la búsqueda
SOULSEEK_QUEUE_GRACE_SECONDS = 20  # sin bytes este tiempo, la descarga no es inmediata

QUEUE_WAIT = "esperar"              # respuesta: seguir en la cola de Soulseek
QUEUE_USE_ALTERNATIVE = "alternativa"  # respuesta: bajar de la otra fuente

REVIEW_DOUBT = "doubt"     # solo hay candidatos dudosos
REVIEW_MISSING = "missing" # no se encontró nada
REVIEW_FAILED = "failed"   # había candidato seguro pero la descarga falló

RETRY_SOULSEEK = "soulseek"  # reintento: búsqueda nueva solo en Soulseek
RETRY_ALL = "all"            # reintento: búsqueda nueva en todas las fuentes
RETRY_LINK = "link"          # reintento: enlace pegado por el usuario

_MP3_EXT = ".mp3"          # extensión de lo que llega de YouTube y Bandcamp
_BANDCAMP_KBPS = 128       # Bandcamp sirve mp3-128 sin recodificar
_FLAC_EXT = ".flac"
_SOULSEEK_CANCELLED = "cancelled"

# Motivo que ve el usuario en la fila de una pista por revisar.
_REVIEW_TEXTS = {
    REVIEW_DOUBT: "solo hay candidatos dudosos",
    REVIEW_MISSING: "no se encontró en ninguna fuente",
    REVIEW_FAILED: "no se pudo bajar",
}

# Fases del cliente Soulseek (`slskpuente/soulseek/descargas/descarga.go`) que el puente pasa tal
# cual. Las finales de fallo (`rechazada`, `agotada`, `fallida`, `cancelada`) y
# cualquier otra caen en PHASE_CONNECTING: en la vuelta siguiente la plaza termina.
_SOULSEEK_PHASES = {
    "en-cola": PHASE_QUEUED,
    "conectando": PHASE_CONNECTING,
    "descargando": PHASE_DOWNLOADING,
    "reintentando": PHASE_CONNECTING,  # espera su turno tras un fallo temporal
    "completa": PHASE_DOWNLOADING,     # recibido entero; falta recoger el resultado
}

# Campos que solo valen para la fase en curso; los demás siguen de una fila a otra.
_PHASE_FIELDS = {
    "fraction": 0.0,
    "bytes": 0,
    "total": 0,
    "speed": 0.0,
    "place": -1,
    "waited": 0.0,
    "wait_limit": 0.0,
    "error": "",
    "path": "",
}

# Fallos de una pista que no abortan el trabajo: se reintenta o se revisa.
_TRACK_ERRORS = (
    downloader.DownloadError,
    web.WebError,
    converter.ConversionError,
    soulseek.SoulseekError,
)


@dataclass(frozen=True)
class MusicRequest:
    """Petición inmutable de la descarga de un lanzamiento musical."""

    url: str
    output_dir: Path
    cookie_source: cookies.CookieSource = field(
        default_factory=lambda: cookies.CookieSource("none", "")
    )
    mp3_bitrate: str = "max"   # bitrate de las pistas de YouTube ("max", "320", …)
    source_order: tuple[str, ...] = finder.DEFAULT_ORDER
    soulseek: SoulseekSettings | None = None


@dataclass(frozen=True)
class AlbumProposal:
    """Propuesta de álbum para que el usuario confirme sus datos comunes."""

    release: Release
    candidates: list[tuple[str, int]]
    choice: ReleaseChoice
    cover_preview: Path | None


@dataclass(frozen=True)
class PlaylistProposal:
    """Propuesta de playlist para que el usuario confirme sus datos comunes."""

    release: Release
    choice: ReleaseChoice
    cover: Path | None
    cover_preview: Path | None
    declared_total: int


@dataclass(frozen=True)
class PlaylistReply:
    """Datos confirmados de la playlist; `cover` ``None`` es sin carátula."""

    choice: ReleaseChoice
    cover: Path | None


@dataclass(frozen=True)
class RetryTrack:
    """Pista que se reintenta y por qué vía."""

    index: int                    # número de orden en el lanzamiento, desde 1
    mode: str                     # RETRY_*
    candidate: Candidate | None = None  # solo con RETRY_LINK


@dataclass(frozen=True)
class MusicRetry:
    """Reintento de pistas fallidas o saltadas de un trabajo de música."""

    release: Release
    choice: ReleaseChoice
    destination: Path
    output_dir: Path
    cookie_source: cookies.CookieSource = field(
        default_factory=lambda: cookies.CookieSource("none", "")
    )
    mp3_bitrate: str = "max"
    source_order: tuple[str, ...] = finder.DEFAULT_ORDER
    soulseek: SoulseekSettings | None = None
    cover_url: str = ""
    cover_path: Path | None = None
    in_collection: bool = True
    service: str = "spotify"
    title: str = ""
    tracks: tuple[RetryTrack, ...] = ()


@dataclass(frozen=True)
class ReviewItem:
    """Pista pendiente de revisión al terminar las descargas automáticas."""

    index: int
    total: int
    track: ReleaseTrack
    artist: str
    reason: str
    matches: tuple[Match, ...]
    detail: str


@dataclass(frozen=True)
class ReviewDecision:
    """Elección del usuario para una pista de la revisión."""

    index: int
    candidate: Candidate | None


@dataclass(frozen=True)
class QueuedTrack:
    """Pista de Soulseek que no bajará de inmediato y tiene alternativa."""

    index: int            # número de la pista en el trabajo, desde 1, como `ReviewItem`
    title: str
    user: str
    queue: int            # cola que anunció el usuario en la búsqueda
    place: int            # puesto real en su cola; -1 si no lo ha dicho
    alternative: Match    # mejor coincidencia segura de otra fuente


QueueChoiceCallback = Callable[[list[QueuedTrack]], str]
ConfirmCallback = Callable[[AlbumProposal], ReleaseChoice | None]
PlaylistCallback = Callable[[PlaylistProposal], PlaylistReply | None]
NoticeCallback = Callable[[str], None]
ReviewCallback = Callable[[list[ReviewItem]], list[ReviewDecision] | None]


def _ensure_not_cancelled(cancel: threading.Event | None) -> None:
    """Lanza ``JobError`` si la cancelación está activada."""
    if cancel is not None and cancel.is_set():
        raise JobError("cancelado")


def _raise_if_cancelled(exc: Exception, cancel: threading.Event | None) -> None:
    """Convierte en ``JobError`` el fallo de una pista debido a la cancelación."""
    cancelled = cancel is not None and cancel.is_set()
    if cancelled or (
        isinstance(exc, soulseek.SoulseekError) and exc.code == _SOULSEEK_CANCELLED
    ):
        raise JobError("cancelado") from exc


def _source_kbps(item: downloader.DownloadedItem) -> float | None:
    """Bitrate de audio de YouTube (``abr``) si es un número positivo."""
    value = item.info.get("abr")
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value > 0:
        return value
    return None


def _notice_sender(on_notice: NoticeCallback | None) -> NoticeCallback:
    """``notice`` que no falla si no hay callback de avisos."""

    def notice(text: str) -> None:
        if on_notice is not None:
            on_notice(text)

    return notice


def _locked(callback: Callable, lock: threading.RLock) -> Callable:
    """Envuelve un callback para que nunca se ejecute a la vez que otro."""

    def guarded(*args, **kwargs):
        with lock:
            return callback(*args, **kwargs)

    return guarded


class _ProgressReporter:
    """Emite ``JobProgress`` global para una canción o un álbum.

    Es monótono hasta `finish`, que da el resultado real aunque quede por debajo.
    """

    def __init__(
        self,
        on_progress: JobProgressCallback,
        total: int,
        in_album: bool,
        searched: bool,
        lock: Any = None,
    ) -> None:
        self._lock = lock if lock is not None else threading.RLock()
        self._on_progress = on_progress
        self._total = total
        self._in_album = in_album
        self._searched = searched
        self._started = time.monotonic()
        self._last_fraction = 0.0
        self._last_message = ""
        self._parts: dict[int, float] = {}  # pista → parte hecha; sin las fallidas
        self.stage = "download"

    def _search(self, done: int, total: int) -> None:
        """Avanza la etapa ``"search"`` con las pistas ya resueltas."""
        value = SEARCH_WEIGHT * (done / total if total else 0.0)
        self._emit_unlocked("search", value, f"Buscando {done}/{total}", float("inf"), 0.0)

    def _search_fraction(self, fraction: float, total: int) -> None:
        """Avanza la búsqueda por pista, sin contar las pistas ya listas."""
        value = SEARCH_WEIGHT * max(0.0, min(1.0, fraction))
        done = round(max(0.0, min(1.0, fraction)) * total)
        self._emit_unlocked("search", value, f"Buscando {done}/{total}", float("inf"), 0.0)

    def _track(
        self,
        stage: str,
        index: int,
        fraction: float,
        eta: float = float("inf"),
        speed: float = 0.0,
    ) -> None:
        """Envía el avance parcial de la pista ``index`` en ``stage``."""
        if stage == "download":
            part = DOWNLOAD_WEIGHT * fraction
        else:
            part = DOWNLOAD_WEIGHT + CONVERT_WEIGHT * fraction
        self._parts[index] = part
        value = sum(self._parts.values()) / self._total
        if self._searched:
            value = SEARCH_WEIGHT + (1.0 - SEARCH_WEIGHT) * value
        message = f"Pista {index}/{self._total}" if self._in_album else ""
        self._emit_unlocked(stage, value, message, eta, speed)

    def _finished(self, index: int) -> None:
        """Anota una pista lista."""
        self._parts[index] = 1.0

    def _failed(self, index: int) -> None:
        """Una pista fallida no suma a la barra."""
        self._parts.pop(index, None)

    def _finish(self, done: int) -> None:
        """Cierra el trabajo con `done` pistas: el 100 % solo si no falta ninguna."""
        self._last_fraction = min(1.0, done / self._total)
        self._emit_unlocked(self.stage, self._last_fraction, self._last_message, float("inf"), 0.0)

    def search(self, done: int, total: int) -> None:
        """Avanza la etapa ``"search"`` con las pistas ya resueltas."""
        with self._lock:
            self._search(done, total)

    def search_fraction(self, fraction: float, total: int) -> None:
        """Avanza la búsqueda por pista, sin contar las pistas ya listas."""
        with self._lock:
            self._search_fraction(fraction, total)

    def track(self, *args, **kwargs) -> None:
        """Envía el avance parcial de una pista."""
        with self._lock:
            self._track(*args, **kwargs)

    def finished(self, index: int) -> None:
        """Anota una pista lista."""
        with self._lock:
            self._finished(index)

    def failed(self, index: int) -> None:
        """Una pista fallida no suma a la barra."""
        with self._lock:
            self._failed(index)

    def finish(self, done: int) -> None:
        """Cierra el trabajo con `done` pistas."""
        with self._lock:
            self._finish(done)

    def _emit_unlocked(
        self, stage: str, value: float, message: str, eta: float, speed: float
    ) -> None:
        value = max(0.0, min(1.0, value))
        value = max(value, self._last_fraction)
        self._last_fraction = value
        self.stage = stage
        self._last_message = message
        self._on_progress(
            JobProgress(
                stage=stage,
                fraction=value,
                elapsed=time.monotonic() - self._started,
                eta=eta,
                message=message,
                speed=speed,
            )
        )


class _RetryGate:
    """Permite actualizar yt-dlp y reintentar como mucho una vez por trabajo."""

    def __init__(self, on_retry_update: Callable[[], bool] | None) -> None:
        self._on_retry_update = on_retry_update
        self._used = False
        self._lock = threading.Lock()

    def download(
        self,
        url: str,
        *,
        output_dir: Path,
        cookie_source: cookies.CookieSource,
        on_progress: Callable[[StageProgress], None],
        cancel: threading.Event | None,
    ) -> list[downloader.DownloadedItem]:
        """Descarga el audio; ante ``DownloadError`` reintenta tras actualizar."""
        try:
            return self._attempt(url, output_dir, cookie_source, on_progress, cancel)
        except downloader.DownloadError:
            if cancel is not None and cancel.is_set():
                raise
            with self._lock:
                if self._on_retry_update is None or self._used:
                    raise
                self._used = True
            if not self._on_retry_update():
                raise
            return self._attempt(url, output_dir, cookie_source, on_progress, cancel)

    def _attempt(
        self,
        url: str,
        output_dir: Path,
        cookie_source: cookies.CookieSource,
        on_progress: Callable[[StageProgress], None],
        cancel: threading.Event | None,
    ) -> list[downloader.DownloadedItem]:
        return downloader.download(
            url,
            output_dir=output_dir,
            cookie_source=cookie_source,
            on_progress=on_progress,
            audio_only=True,
            playlist=False,
            cancel=cancel,
        )


def _fetch_release(request: MusicRequest, notice: NoticeCallback) -> Release:
    """Lee el lanzamiento del servicio que corresponde a la URL."""
    service = release.detect_service(request.url)
    if service == release.SERVICE_SPOTIFY:
        notice("Leyendo datos de Spotify…")
        try:
            return spotify.fetch_release(request.url)
        except spotify.SpotifyError as exc:
            raise JobError(str(exc)) from exc
    if service == release.SERVICE_BANDCAMP:
        notice("Leyendo datos de Bandcamp…")
        try:
            return bandcamp.fetch_release(request.url)
        except bandcamp.BandcampError as exc:
            raise JobError(str(exc)) from exc
    if service == release.SERVICE_SOUNDCLOUD:
        notice("Leyendo datos de SoundCloud…")
        try:
            return soundcloud.fetch_release(request.url)
        except soundcloud.SoundCloudError as exc:
            raise JobError(str(exc)) from exc
    if service == release.SERVICE_YTMUSIC_ALBUM:
        notice("Leyendo datos de YouTube Music…")
        try:
            return ytmusic.fetch_album(request.url)
        except ytmusic.YTMusicError as exc:
            raise JobError(str(exc)) from exc
    raise JobError(
        "Este enlace no es de Spotify, Bandcamp, SoundCloud ni de un álbum de "
        "YouTube Music: usa la pestaña YouTube."
    )


def _announce_release(fetched: Release, notice: NoticeCallback) -> None:
    """Avisa del lanzamiento leído, con el año solo si se conoce."""
    if fetched.kind == KIND_PLAYLIST:
        notice(f"Playlist «{fetched.title}», {len(fetched.tracks)} pistas.")
    elif fetched.kind == KIND_ALBUM:
        year = f" ({fetched.year})" if fetched.year else ""
        count = len(fetched.tracks)
        notice(f"{fetched.artist} — {fetched.title}{year}, {count} pistas.")
    else:
        notice(f"{fetched.artist} — {fetched.tracks[0].title}.")


def _fetch_cover(
    fetched: Release, work: Path, notice: NoticeCallback, cancel: threading.Event | None
) -> Path | None:
    """Baja la portada; si falla, avisa y se sigue sin ella."""
    if not fetched.cover_url:
        return None
    try:
        return web.fetch_to_file(fetched.cover_url, work / "cover.jpg", cancel=cancel)
    except web.WebError as exc:
        if cancel is not None and cancel.is_set():
            raise JobError("cancelado") from exc
        notice("No se pudo bajar la portada; se sigue sin ella.")
        return None


def _make_preview(cover: Path | None, work: Path) -> Path | None:
    """PNG cuadrado para la vista previa; ``None`` si no hay portada o falla."""
    if cover is None:
        return None
    try:
        return converter.make_cover_preview(cover, work / "cover.png")
    except converter.ConversionError:
        return None


def _choose(
    fetched: Release,
    work: Path,
    cover: Path | None,
    on_confirm: ConfirmCallback | None,
    in_album: bool,
    cancel: threading.Event | None,
) -> ReleaseChoice:
    """Elección de artista/álbum/año: diálogo en álbum, defecto en canción."""
    if not in_album:
        return release.default_choice(fetched)

    _ensure_not_cancelled(cancel)
    proposal = AlbumProposal(
        release=fetched,
        candidates=release.artist_candidates(fetched),
        choice=release.default_choice(fetched),
        cover_preview=_make_preview(cover, work),
    )
    choice = on_confirm(proposal) if on_confirm is not None else proposal.choice
    if choice is None:
        raise JobError("cancelado")
    if not choice.artist.strip():
        choice = replace(choice, artist=proposal.choice.artist)
    return choice


def _warn_short_playlist(fetched: Release, warn: NoticeCallback) -> None:
    """Avisa si Spotify anuncia más elementos de los que ha dado como pistas."""
    if fetched.kind == KIND_PLAYLIST and fetched.declared_total > len(fetched.tracks):
        warn(
            f"Spotify solo dio {len(fetched.tracks)} de {fetched.declared_total} "
            "pistas de la playlist; las demás pueden ser episodios o pistas no "
            "disponibles."
        )


def _choose_playlist(
    fetched: Release,
    work: Path,
    cover: Path | None,
    on_confirm_playlist: PlaylistCallback | None,
    cancel: threading.Event | None,
) -> tuple[ReleaseChoice, Path | None]:
    """Datos y carátula de la playlist: los del diálogo o los propuestos."""
    _ensure_not_cancelled(cancel)
    proposal = PlaylistProposal(
        release=fetched,
        choice=release.default_playlist_choice(fetched, time.strftime("%Y")),
        cover=cover,
        cover_preview=_make_preview(cover, work),
        declared_total=fetched.declared_total,
    )
    if on_confirm_playlist is None:
        return proposal.choice, proposal.cover
    reply = on_confirm_playlist(proposal)
    if reply is None:
        raise JobError("cancelado")
    choice = reply.choice
    if not choice.artist.strip():
        choice = replace(choice, artist=proposal.choice.artist)
    return choice, reply.cover


@dataclass(frozen=True)
class _TrackContext:
    """Datos comunes para procesar una pista del lanzamiento."""

    track: ReleaseTrack
    index: int
    total: int
    work: Path
    destination: Path
    tags: TrackTags
    cover: Path | None

    def final(self, ext: str) -> Path:
        """Ruta libre de destino; se pide al conocer el formato del audio."""
        return unique_destination(
            self.destination / album.track_filename(self.tags, ext)
        )


@dataclass
class _Pending:
    """Pista pendiente: para reintentar (FAILED) o para revisar."""

    context: _TrackContext
    reason: str
    matches: tuple[Match, ...]
    detail: str


def _candidate_fields(candidate: Candidate, attempt: int, attempts: int) -> dict:
    """Campos de la fila que dependen del candidato en curso."""
    return {
        "source": candidate.source,
        "url": candidate.url if candidate.source != SOURCE_SOULSEEK else "",
        "user": candidate.user,
        "ext": candidate.ext,
        "bitrate": candidate.bitrate,
        "attempt": attempt,
        "attempts": attempts,
    }


def _transfer_fraction(state: TransferState) -> float:
    """Avance de una descarga de Soulseek; 0 si no se conoce el tamaño."""
    return min(state.bytes / state.total, 1.0) if state.total > 0 else 0.0


def _transfer_fields(state: TransferState, waited: float, wait_limit: float) -> dict:
    """Fase y datos de una descarga de Soulseek, según lo que importa en esa fase."""
    phase = _SOULSEEK_PHASES.get(state.phase, PHASE_CONNECTING)
    if phase == PHASE_DOWNLOADING:
        return {
            "phase": phase,
            "fraction": _transfer_fraction(state),
            "bytes": state.bytes,
            "total": max(state.total, 0),
            "speed": float(state.speed),
        }
    # A segundos enteros: entre sondeos del mismo segundo la fila no cambia.
    return {
        "phase": phase,
        "place": state.place,
        "waited": float(int(waited)),
        "wait_limit": float(wait_limit),
    }


class _TrackEvents:
    """Filas de la tabla de pistas: recuerda la última de cada una y no la repite.

    Las pistas se nombran con su índice del trabajo, desde 1, y la fila lleva el
    índice desde 0. Sin callback no hace nada.
    """

    def __init__(
        self,
        on_track: TrackCallback | None,
        lock: Any = None,
    ) -> None:
        self._on_track = on_track
        self._last: dict[int, TrackUpdate] = {}
        self._lock = lock if lock is not None else threading.RLock()

    @property
    def active(self) -> bool:
        """¿Hay quien reciba las filas?"""
        return self._on_track is not None

    def register(self, contexts: list[_TrackContext], artist: str) -> None:
        """Crea todas las filas en `PHASE_PENDING`."""
        with self._lock:
            for context in contexts:
                track = context.track
                self._send(
                    context.index,
                    TrackUpdate(
                        index=context.index - 1,
                        number=track.number,
                        title=track.title,
                        artist=track.artist or artist,
                        phase=PHASE_PENDING,
                    ),
                )

    def phase(self, index: int, phase: str, **fields) -> None:
        """Pasa la fila a `phase`; `fields` son los campos que cambian."""
        with self._lock:
            if self.active:
                base = replace(self._last[index], phase=phase, **_PHASE_FIELDS)
                self._send(index, replace(base, **fields))

    def transfer(
        self, index: int, state: TransferState, waited: float, wait_limit: float, **fields
    ) -> None:
        """Refleja el estado de una descarga de Soulseek."""
        data = _transfer_fields(state, waited, wait_limit)
        self.phase(index, data.pop("phase"), **data, **fields)

    def skip_if_review(self, index: int) -> None:
        """La fila que esperaba revisión se queda sin bajar."""
        with self._lock:
            if self.active and self._last[index].phase == PHASE_REVIEW:
                self.phase(index, PHASE_SKIPPED)

    def _send(self, index: int, update: TrackUpdate) -> None:
        if self.active and update != self._last.get(index):
            self._last[index] = update
            self._on_track(update)

    def retarget(self, current: Path, target: Path) -> None:
        """Reemite las filas listas con la carpeta nueva, sin tocar sus demás campos."""
        with self._lock:
            if not self.active:
                return
            for index, update in list(self._last.items()):
                if update.phase != PHASE_DONE or not update.path:
                    continue
                path = Path(update.path)
                if path.parent != current:
                    continue
                self._send(index, replace(update, path=str(target / path.name)))


@dataclass
class _JobContext:
    """Estado compartido del trabajo durante las pasadas de pistas."""

    request: MusicRequest
    fetched: Release
    choice: ReleaseChoice
    work: Path
    destination: Path
    in_collection: bool
    cover: Path | None
    total: int
    callbacks_lock: Any
    reporter: _ProgressReporter
    notice: NoticeCallback
    warn: NoticeCallback
    on_review: ReviewCallback | None
    cookie_source: cookies.CookieSource
    retry_gate: _RetryGate
    cancel: threading.Event | None
    source_order: tuple[str, ...]
    soulseek_client: soulseek.SoulseekClient | None
    soulseek_ids: Iterator[int]  # numera los ficheros temporales de Soulseek
    events: _TrackEvents
    on_source: SourceCallback | None
    on_queue_choice: QueueChoiceCallback | None
    queue_gate: Any = None


def _finish_track(job: _JobContext, context: _TrackContext, path: Path) -> Path:
    """Marca la pista como lista con el formato y la ruta del fichero final."""
    job.reporter.finished(context.index)
    job.events.phase(
        context.index,
        PHASE_DONE,
        ext=path.suffix,
        fraction=1.0,
        path=str(path),
    )
    return path


def _mark_failed(job: _JobContext, index: int, error: str) -> None:
    """La pista se queda sin bajar: fila fallida y sin parte en la barra."""
    job.reporter.failed(index)
    job.events.phase(index, PHASE_FAILED, error=error)


def _process_stream_track(
    context: _TrackContext,
    job: _JobContext,
    stream_url: str,
    kbps: int = _BANDCAMP_KBPS,
) -> Path:
    """Baja un MP3 de escucha abierta y lo etiqueta sin recodificar."""
    started = time.monotonic()
    tmp = context.work / f"{context.index:03d}.mp3"

    def on_download(received: int, size: int | None) -> None:
        elapsed = time.monotonic() - started
        speed = received / elapsed if elapsed > 0 else 0.0
        fraction = received / size if size else 0.0
        job.reporter.track("download", context.index, fraction, float("inf"), speed)
        job.events.phase(
            context.index,
            PHASE_DOWNLOADING,
            fraction=fraction,
            bytes=received,
            total=size or 0,
            speed=speed,
        )

    web.fetch_to_file(stream_url, tmp, on_progress=on_download, cancel=job.cancel)

    def on_tag(progress: StageProgress) -> None:
        job.reporter.track("tag", context.index, progress.fraction, progress.eta, 0.0)
        job.events.phase(context.index, PHASE_TAGGING, fraction=progress.fraction)

    job.events.phase(context.index, PHASE_TAGGING, ext=_MP3_EXT, bitrate=kbps)
    path = converter.tag_mp3(
        tmp,
        output_path=context.final(_MP3_EXT),
        tags=context.tags,
        cover=context.cover,
        on_progress=on_tag,
        cancel=job.cancel,
    )
    return _finish_track(job, context, path)


def _known_kbps(requested: str, source_kbps: float | None) -> int:
    """Bitrate del MP3 que saldrá, sin sondear el audio; 0 si aún no se sabe.

    Un valor pedido no válido da 0: lo rechaza `convert_to_mp3` con su mensaje.
    """
    if requested == converter.MP3_MAX_BITRATE and source_kbps is None:
        return 0
    try:
        return converter.choose_mp3_bitrate(requested, source_kbps)
    except ValueError:
        return 0


def _download_audio(context: _TrackContext, job: _JobContext, url: str) -> Path:
    """Baja el audio de `url` con yt-dlp y lo convierte a MP3 etiquetado."""
    source = job.cookie_source

    def on_download(progress: StageProgress) -> None:
        job.reporter.track(
            "download", context.index, progress.fraction, progress.eta, progress.speed
        )
        job.events.phase(
            context.index,
            PHASE_DOWNLOADING,
            fraction=progress.fraction,
            speed=progress.speed,
        )

    items = job.retry_gate.download(
        url,
        output_dir=context.work,
        cookie_source=source,
        on_progress=on_download,
        cancel=job.cancel,
    )
    item = items[0]

    def on_mp3(progress: StageProgress) -> None:
        job.reporter.track("mp3", context.index, progress.fraction, progress.eta, 0.0)
        job.events.phase(context.index, PHASE_CONVERTING, fraction=progress.fraction)

    source_kbps = _source_kbps(item)
    job.events.phase(
        context.index,
        PHASE_CONVERTING,
        ext=_MP3_EXT,
        bitrate=_known_kbps(job.request.mp3_bitrate, source_kbps),
    )
    path = converter.convert_to_mp3(
        item.path,
        output_path=context.final(_MP3_EXT),
        bitrate=job.request.mp3_bitrate,
        source_kbps=source_kbps,
        tags=context.tags,
        cover=context.cover,
        on_progress=on_mp3,
        cancel=job.cancel,
    )
    # ffmpeg etiqueta en la misma pasada que convierte: esta fase solo se atraviesa.
    job.events.phase(context.index, PHASE_TAGGING, fraction=1.0)
    return _finish_track(job, context, path)


def _soulseek_local(job: _JobContext, candidate: Candidate) -> Path:
    """Fichero temporal propio: una descarga cancelada puede seguir escribiendo."""
    return job.work / f"slsk-{next(job.soulseek_ids)}{candidate.ext}"


def _tag_soulseek(
    job: _JobContext, context: _TrackContext, candidate: Candidate, path: Path
) -> Path:
    """Etiqueta sin recodificar lo bajado de Soulseek y lo deja en su destino."""

    def on_tag(progress: StageProgress) -> None:
        job.reporter.track("tag", context.index, progress.fraction, progress.eta, 0.0)
        job.events.phase(context.index, PHASE_TAGGING, fraction=progress.fraction)

    job.events.phase(context.index, PHASE_TAGGING)
    final = converter.tag_audio(
        path,
        output_path=context.final(candidate.ext),
        tags=context.tags,
        cover=context.cover,
        on_progress=on_tag,
        cancel=job.cancel,
    )
    return _finish_track(job, context, final)


def _announce_candidate(
    job: _JobContext, context: _TrackContext, candidate: Candidate
) -> None:
    """Avisa de la fuente de la que sale una pista, si no lo dice ya su fila."""
    if job.events.active:
        return
    label = SOURCE_LABELS[candidate.source]
    job.notice(
        f"Pista {context.index}/{context.total}: {context.track.title} ← {label}"
    )


def _download_candidate(
    job: _JobContext,
    context: _TrackContext,
    candidate: Candidate,
    attempt: int = 1,
    attempts: int = 1,
) -> Path:
    """Avisa del candidato elegido y lo descarga según de dónde venga."""
    _announce_candidate(job, context, candidate)
    from_soulseek = candidate.source == SOURCE_SOULSEEK
    job.events.phase(
        context.index,
        PHASE_CONNECTING if from_soulseek else PHASE_DOWNLOADING,
        **_candidate_fields(candidate, attempt, attempts),
    )
    if from_soulseek:
        return _download_soulseek(
            job,
            context,
            candidate,
            attempt,
            attempts,
            lambda: (0.0, False),
            lambda: [],
            job.queue_gate if job.queue_gate is not None else _QueueGate(job),
        )
    if candidate.stream_url:
        kbps = candidate.bitrate or _BANDCAMP_KBPS
        return _process_stream_track(context, job, candidate.stream_url, kbps)
    return _download_audio(context, job, candidate.url)


class _QueueGate:
    """Decisión ante la cola de Soulseek: una sola pregunta por trabajo."""

    def __init__(self, job: "_JobContext") -> None:
        self._job = job
        self._choice: str | None = None
        self._noticed: set[int] = set()
        self._asking = False
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)

    def move(self, index: int, candidate: Candidate, alternatives: list[Match]) -> str:
        """Texto con el que se descarta el candidato si toca usar la alternativa."""
        with self._lock:
            alternative = _other_alternative(candidate, alternatives)
            if self._choice != QUEUE_USE_ALTERNATIVE or alternative is None:
                return ""
        return self._message(index, candidate, alternative)

    def check(
        self,
        index: int,
        candidate: Candidate,
        alternatives: list[Match],
        state: TransferState,
        waited: float,
    ) -> str:
        """Pregunta (una vez) si una descarga encolada debe pasar a su alternativa.

        La pregunta se hace con el cerrojo suelto: las demás descargas de Soulseek
        siguen sondeando y no se quedan paradas mientras el usuario decide.
        """
        notice = ""
        ask = None
        with self._cond:
            if state.bytes > 0 or waited < SOULSEEK_QUEUE_GRACE_SECONDS:
                return ""
            if 0 <= state.place <= carriles.QUEUE_PLACE_KEEP:
                return ""
            alternative = _other_alternative(candidate, alternatives)
            if alternative is None:
                if index not in self._noticed:
                    self._noticed.add(index)
                    notice = (
                        f"{_track_label(self._job, index)}, cola de {candidate.user}: "
                        "sin alternativa, se espera en Soulseek."
                    )
            else:
                while self._asking:
                    self._cond.wait()
                if self._choice is None:
                    self._asking = True
                    ask = (index, candidate, state, alternative)
        if notice:
            self._job.notice(notice)
        if ask is not None:
            try:
                self._ask(*ask)
            finally:
                with self._cond:
                    self._asking = False
                    self._cond.notify_all()
        with self._cond:
            if self._choice != QUEUE_USE_ALTERNATIVE:
                return ""
            alternative = _other_alternative(candidate, alternatives)
            if alternative is None:
                return ""
        return self._message(index, candidate, alternative)

    def _ask(
        self,
        index: int,
        candidate: Candidate,
        state: TransferState,
        alternative: Match,
    ) -> None:
        callback = self._job.on_queue_choice
        if callback is None:
            self._choice = QUEUE_WAIT
            return
        answer = callback(
            [
                QueuedTrack(
                    index=index,
                    title=self._job.fetched.tracks[index - 1].title,
                    user=candidate.user,
                    queue=candidate.queue,
                    place=state.place,
                    alternative=alternative,
                )
            ]
        )
        _ensure_not_cancelled(self._job.cancel)
        with self._cond:
            self._choice = (
                QUEUE_USE_ALTERNATIVE
                if answer == QUEUE_USE_ALTERNATIVE
                else QUEUE_WAIT
            )

    def _message(self, index: int, candidate: Candidate, alternative: Match) -> str:
        label = SOURCE_LABELS[alternative.candidate.source]
        text = f"cola de {candidate.user}: pasa a {label}"
        self._job.notice(f"{_track_label(self._job, index)}, {text}")
        return text


def _other_alternative(candidate: Candidate, alternatives: list[Match]) -> Match | None:
    """Mejor coincidencia segura de otra fuente que la del candidato en curso."""
    for match in alternatives:
        if match.candidate.source != candidate.source:
            return match
    return None


def _track_label(job: _JobContext, index: int) -> str:
    title = job.fetched.tracks[index - 1].title
    return f"Pista {index}/{job.total} «{title}»"


def _download_soulseek(
    job: _JobContext,
    context: _TrackContext,
    candidate: Candidate,
    attempt: int,
    attempts: int,
    limit: Callable[[], tuple[float, bool]],
    alternatives: Callable[[], list[Match]],
    gate: _QueueGate,
) -> Path:
    """Baja un candidato de Soulseek con la espera adaptada a lo que haya detrás."""
    if job.soulseek_client is None:
        raise soulseek.SoulseekError(
            "no_bridge", "Soulseek no está activo en este trabajo; actívalo en sus ajustes."
        )
    job.events.phase(
        context.index,
        PHASE_CONNECTING,
        **_candidate_fields(candidate, attempt, attempts),
    )
    transfer = job.soulseek_client.start_download(
        candidate.user,
        candidate.remote_path,
        _soulseek_local(job, candidate),
        candidate.size,
    )
    timer = slsk_batch.StallTimer(0)
    while not transfer.finished():
        if job.cancel is not None and job.cancel.is_set():
            transfer.cancel()
            raise JobError("cancelado")
        state = transfer.state()
        timer.stalled(state.bytes)  # solo reinicia la espera al recibir bytes
        waited = timer.waited()
        try:
            move = gate.check(context.index, candidate, alternatives(), state, waited)
        except BaseException:
            transfer.cancel()
            raise
        if move:
            transfer.cancel()
            raise carriles.CandidateRejected(move)
        base, alternative = limit()
        wait_limit = carriles.wait_limit(
            base, state.place, state.bytes, alternative
        )
        if wait_limit > 0 and waited >= wait_limit:
            transfer.cancel()
            raise soulseek.SoulseekError(
                "stalled", slsk_batch.stall_message(candidate, wait_limit)
            )
        fraction = state.bytes / state.total if state.total > 0 else 0.0
        job.reporter.track(
            "download", context.index, fraction, float("inf"), state.speed
        )
        job.events.transfer(
            context.index,
            state,
            waited,
            wait_limit,
            **_candidate_fields(candidate, attempt, attempts),
        )
        time.sleep(slsk_batch.POLL_SECONDS)
    return _tag_soulseek(job, context, candidate, transfer.result())


def _download_lane_candidate(
    job: _JobContext,
    by_index: dict[int, _TrackContext],
    gate: _QueueGate,
    index: int,
    candidate: Candidate,
    attempt: int,
    attempts: int,
    limit: Callable[[], tuple[float, bool]],
    alternatives: Callable[[], list[Match]],
) -> Path:
    """Descarga el candidato de un carril, con la cola de Soulseek si toca."""
    context = by_index[index]
    try:
        if candidate.source == SOURCE_SOULSEEK:
            move = gate.move(index, candidate, alternatives())
            if move:
                raise carriles.CandidateRejected(move)
            return _download_soulseek(
                job, context, candidate, attempt, attempts, limit, alternatives, gate
            )
        return _download_candidate(job, context, candidate, attempt, attempts)
    except _TRACK_ERRORS as exc:
        raise carriles.DownloadFailed(str(exc)) from exc


def _resolutions(
    matches: dict[int, tuple[Match, ...]], contexts: list[_TrackContext]
) -> dict[int, Resolution]:
    """Estado de búsqueda por pista, como lo espera el resumen de siempre."""
    result: dict[int, Resolution] = {}
    for context in contexts:
        if context.track.stream_url or context.track.source_url:
            continue
        found = matches.get(context.index, ())
        if any(match.level == trackmatch.LEVEL_SURE for match in found):
            status = finder.STATUS_SURE
        elif found:
            status = finder.STATUS_DOUBT
        else:
            status = finder.STATUS_MISSING
        result[context.index] = Resolution(
            context.index, status, tuple(found[: finder.MAX_CANDIDATES])
        )
    return result


def _download_tracks(job: _JobContext) -> dict[int, Path]:
    """Resuelve todas las pistas del lanzamiento con un carril por servicio."""
    return _download_selected(job, _all_contexts(job), job.source_order)


def _download_selected(
    job: _JobContext,
    contexts: list[_TrackContext],
    order: tuple[str, ...],
    *,
    use_source_url: bool = True,
) -> dict[int, Path]:
    """Resuelve las pistas indicadas con un carril por servicio y las revisa.

    `use_source_url=False` descarta los enlaces propios de las pistas: los
    reintentos de todas las fuentes o solo de Soulseek tienen que volver a buscar.
    """
    job.events.register(contexts, job.choice.artist)
    by_index = {context.index: context for context in contexts}
    direct_tracks = [
        context.track
        if use_source_url
        else replace(context.track, source_url="", source="")
        for context in contexts
    ]
    specs = [
        carriles.TrackSpec(
            index=context.index,
            total=context.total,
            title=track.title,
            artist=track.artist or job.choice.artist,
            duration=track.duration,
            stream_url=track.stream_url,
            source_url=track.source_url,
            source=track.source,
        )
        for context, track in zip(contexts, direct_tracks)
    ]
    if order and job.on_source is None:
        job.notice(f"Buscando las pistas en {_join_labels(order)}…")
    searcher = finder.SourceSearch(
        job.fetched,
        job.choice,
        sources=_sources(job),
        on_warning=job.warn,
        cancel=job.cancel,
    )
    gate = job.queue_gate if job.queue_gate is not None else _QueueGate(job)
    job.queue_gate = gate

    def search_carril(
        source: str, indexes: list[int], on_track: carriles.TrackCallback
    ) -> dict[int, list[Match]]:
        if source == SOURCE_SOULSEEK and job.soulseek_client is None:
            for index in indexes:
                on_track(index, [])
            return {}
        return searcher.search(source, indexes, on_track)

    def on_phase(index: int, phase: str, **fields) -> None:
        reason = fields.pop("reason", "")
        if phase == PHASE_REVIEW and reason in _REVIEW_TEXTS:
            if reason == REVIEW_FAILED:
                error = fields.pop("error", "") or _REVIEW_TEXTS[REVIEW_FAILED]
                if job.on_review is None:
                    job.events.phase(index, PHASE_FAILED, error=error)
                    return
            else:
                fields.pop("error", None)
                error = _REVIEW_TEXTS[reason]
            job.events.phase(index, PHASE_REVIEW, error=error, **fields)
            return
        job.events.phase(index, phase, **fields)

    def on_source_locked(update) -> None:
        with job.callbacks_lock:
            if job.on_source is not None:
                job.on_source(update)

    def on_step(fraction: float) -> None:
        job.reporter.search_fraction(fraction, job.total)

    outcome = carriles.run(
        specs,
        order,
        search=search_carril,
        download=functools.partial(_download_lane_candidate, job, by_index, gate),
        on_phase=on_phase,
        on_source=on_source_locked if job.on_source is not None else None,
        on_step=on_step,
        soulseek_wait=(
            job.request.soulseek.wait_seconds if job.request.soulseek else 180.0
        ),
        cancel=job.cancel,
    )
    _announce_search(job.notice, _resolutions(outcome.matches, contexts))
    results = dict(outcome.paths)
    failures: list[_Pending] = []
    pending_review: list[_Pending] = []
    for index, error in sorted(outcome.failures.items()):
        context = by_index[index]
        failures.append(
            _Pending(
                context,
                REVIEW_FAILED,
                outcome.matches.get(index, ()),
                error or _REVIEW_TEXTS[REVIEW_FAILED],
            )
        )
        if job.on_review is not None:
            job.events.phase(
                index, PHASE_REVIEW, error=error or _REVIEW_TEXTS[REVIEW_FAILED]
            )
        else:
            job.events.phase(
                index, PHASE_FAILED, error=error or _REVIEW_TEXTS[REVIEW_FAILED]
            )
    for index, reason in sorted(outcome.pending.items()):
        context = by_index[index]
        matches = outcome.matches.get(index, ())
        why = REVIEW_DOUBT if reason == "doubt" else REVIEW_MISSING
        pending_review.append(_Pending(context, why, matches, ""))
        job.events.phase(
            index,
            PHASE_REVIEW,
            source=matches[0].candidate.source if matches else "",
            url="",
            error=_REVIEW_TEXTS[why],
        )
    pending_review.extend(
        entry for entry in failures if entry.context.index not in results
    )
    _review(job, pending_review, results)
    for entry in failures:
        if entry.context.index not in results:
            job.warn(_failure_message(entry.context, Exception(entry.detail)))
    return results


def _failure_message(context: _TrackContext, error: Exception) -> str:
    """Aviso de una pista que no se pudo bajar."""
    return (
        f"Pista {context.index}/{context.total} "
        f"«{context.track.title}» no se pudo bajar: {error}"
    )


def _review_notice(count: int) -> str:
    """Aviso de revisión, en singular cuando solo queda una pista."""
    if count == 1:
        return "Hay 1 pista por revisar."
    return f"Hay {count} pistas por revisar."


def _review_item(job: _JobContext, pending: _Pending) -> ReviewItem:
    """Convierte una pendiente en el elemento que recibe el usuario."""
    context = pending.context
    return ReviewItem(
        index=context.index,
        total=context.total,
        track=context.track,
        artist=context.track.artist or job.choice.artist,
        reason=pending.reason,
        matches=pending.matches,
        detail=pending.detail,
    )


def _apply_decision(
    job: _JobContext,
    pending: _Pending,
    decision: ReviewDecision,
    results: dict[int, Path],
) -> None:
    """Procesa la decisión de una pista revisada; elige o la deja fuera."""
    context = pending.context
    if decision.candidate is None:
        job.events.skip_if_review(context.index)
        return
    try:
        results[context.index] = _download_candidate(job, context, decision.candidate)
    except _TRACK_ERRORS as exc:
        _raise_if_cancelled(exc, job.cancel)
        _mark_failed(job, context.index, str(exc))
        job.warn(_failure_message(context, exc))


def _skip_unreviewed(job: _JobContext, pending: list[_Pending]) -> None:
    """Da su fase final a las pistas que nadie ha revisado."""
    for entry in pending:
        job.events.skip_if_review(entry.context.index)


def _review(
    job: _JobContext, pending: list[_Pending], results: dict[int, Path]
) -> None:
    """Ofrece al usuario las pistas pendientes y aplica sus decisiones."""
    if job.on_review is None or not pending:
        _skip_unreviewed(job, pending)
        return
    _ensure_not_cancelled(job.cancel)
    ordered = sorted(pending, key=lambda item: item.context.index)
    items = [_review_item(job, item) for item in ordered]
    job.notice(_review_notice(len(items)))
    decisions = job.on_review(items)
    if not decisions:
        _skip_unreviewed(job, ordered)
        return
    by_index = {decision.index: decision for decision in decisions}
    for entry in ordered:
        _ensure_not_cancelled(job.cancel)
        decision = by_index.get(entry.context.index)
        if decision is not None:
            _apply_decision(job, entry, decision, results)
        else:
            job.events.skip_if_review(entry.context.index)

def _all_contexts(job: _JobContext) -> list[_TrackContext]:
    """Contextos de todas las pistas del lanzamiento."""
    return [
        _TrackContext(
            track=track,
            index=index,
            total=job.total,
            work=job.work,
            destination=job.destination,
            tags=release.track_tags(job.fetched, track, job.choice),
            cover=job.cover,
        )
        for index, track in enumerate(job.fetched.tracks, start=1)
    ]


def _announce_search(
    notice: NoticeCallback, resolutions: dict[int, Resolution]
) -> None:
    """Resume cuántas pistas quedaron seguras, dudosas o sin encontrar."""
    total = len(resolutions)
    if total == 0:
        return
    sure = sum(r.status == finder.STATUS_SURE for r in resolutions.values())
    doubt = sum(r.status == finder.STATUS_DOUBT for r in resolutions.values())
    missing = total - sure - doubt
    notice(
        f"Encontradas {sure} de {total} pistas con seguridad; "
        f"{doubt} dudosas; {missing} sin encontrar."
    )


def _join_labels(order: tuple[str, ...]) -> str:
    """Nombres de las fuentes, en su orden, unidos con comas y una «y» final."""
    labels = [SOURCE_LABELS[source] for source in order]
    if len(labels) < 2:
        return "".join(labels)
    return f"{', '.join(labels[:-1])} y {labels[-1]}"


def _sources(job: _JobContext) -> finder.Sources:
    """Fuentes de búsqueda reales, con Soulseek si este trabajo lo usa."""
    if job.soulseek_client is None:
        return finder.default_sources(job.cancel)
    seeker = finder.SoulseekFinder(
        job.soulseek_client, job.request.soulseek.quality, job.cancel
    )
    return finder.default_sources(job.cancel, seeker)


def _album_destination(
    request: MusicRequest, fetched: Release, choice: ReleaseChoice, in_collection: bool
) -> Path:
    """Carpeta destino: subcarpeta de la colección o la de salida en canción."""
    if not in_collection:
        return request.output_dir
    first_tags = release.track_tags(fetched, fetched.tracks[0], choice)
    destination = request.output_dir / album.album_folder_name(first_tags)
    destination.mkdir(parents=True, exist_ok=True)
    return destination


def _searchable(fetched: Release) -> bool:
    """¿Hay alguna pista sin enlace propio que haya que buscar?"""
    return any(not track.stream_url and not track.source_url for track in fetched.tracks)


def _has_account(settings: SoulseekSettings | None) -> bool:
    """¿Hay usuario y contraseña de Soulseek?"""
    return settings is not None and bool(settings.user.strip() and settings.password)


def _active_order(request: MusicRequest, warn: NoticeCallback) -> tuple[str, ...]:
    """Fuentes del trabajo: sin cuenta, Soulseek se salta o no hay nada que hacer."""
    order = request.source_order
    if SOURCE_SOULSEEK not in order or _has_account(request.soulseek):
        return order
    rest = tuple(source for source in order if source != SOURCE_SOULSEEK)
    if not rest:
        raise JobError(
            "Soulseek es la única fuente activa y no tiene cuenta: "
            "escríbela en la pestaña Spotify."
        )
    warn("Soulseek está activado sin cuenta; se salta.")
    return rest


def _mark_flac_folder(job: _JobContext, paths: list[Path]) -> list[Path]:
    """Pone o quita [FLAC] según sean todos los ficheros de la carpeta final."""
    if not job.in_collection:
        return paths
    all_flac = bool(paths) and all(
        path.suffix.lower() == _FLAC_EXT for path in paths
    )
    tags = release.track_tags(job.fetched, job.fetched.tracks[0], job.choice)
    wanted = album.album_folder_name(tags, flac=all_flac)
    current = job.destination
    if current.name == wanted:
        return paths
    target = current.with_name(wanted)
    if target.exists():
        job.warn(
            f"Ya existe la carpeta «{target.name}»; se conserva «{current.name}»."
        )
        return paths
    try:
        current.rename(target)
    except OSError as exc:
        job.warn(
            f"No se pudo renombrar la carpeta a «{target.name}» ({exc}); "
            f"se conserva «{current.name}»."
        )
        return paths
    job.events.retarget(current, target)
    return [target / path.name for path in paths]


def _collect_results(job: _JobContext) -> list[Path]:
    """Baja las pistas y cierra el trabajo con su resumen y sus rutas finales."""
    results = _download_tracks(job)
    if not results:
        raise JobError("No se pudo bajar ninguna pista.")
    missing = job.total - len(results)
    if missing > 0:
        job.warn(f"Faltan {missing} de {job.total} pistas (ver arriba).")
    paths = _mark_flac_folder(job, [results[index] for index in sorted(results)])
    job.reporter.finish(len(results))
    return paths


def _confirm(
    fetched: Release,
    work: Path,
    cover: Path | None,
    on_confirm: ConfirmCallback | None,
    on_confirm_playlist: PlaylistCallback | None,
    in_collection: bool,
    cancel: threading.Event | None,
) -> tuple[ReleaseChoice, Path | None]:
    """Datos comunes y carátula con los que se etiquetará el lanzamiento."""
    if fetched.kind == KIND_PLAYLIST:
        return _choose_playlist(fetched, work, cover, on_confirm_playlist, cancel)
    return _choose(fetched, work, cover, on_confirm, in_collection, cancel), cover


def _process(
    request: MusicRequest,
    fetched: Release,
    work: Path,
    on_progress: JobProgressCallback,
    notice: NoticeCallback,
    *,
    warn: NoticeCallback,
    on_confirm: ConfirmCallback | None,
    on_confirm_playlist: PlaylistCallback | None,
    on_review: ReviewCallback | None,
    on_retry_update: Callable[[], bool] | None,
    cancel: threading.Event | None,
    on_track: TrackCallback | None,
    on_source: SourceCallback | None,
    on_queue_choice: QueueChoiceCallback | None,
    on_release: Callable[[Release, ReleaseChoice], None] | None = None,
) -> list[Path]:
    """Recorrido completo; abre el cliente de Soulseek y lo cierra siempre."""
    searchable = _searchable(fetched)
    # Sin nada que buscar, las fuentes no cuentan: ni avisos ni cliente.
    order = _active_order(request, warn) if searchable else ()
    client = (
        soulseek.SoulseekClient(request.soulseek) if SOURCE_SOULSEEK in order else None
    )
    in_collection = fetched.kind in (KIND_ALBUM, KIND_PLAYLIST)
    total = len(fetched.tracks)
    try:
        _warn_short_playlist(fetched, warn)
        cover = _fetch_cover(fetched, work, warn, cancel)
        choice, cover = _confirm(
            fetched, work, cover, on_confirm, on_confirm_playlist, in_collection, cancel
        )
        if on_release is not None:
            on_release(fetched, choice)
        lock = threading.RLock()
        report = _locked(on_progress, lock)
        notice_locked = _locked(notice, lock)
        warn_locked = _locked(warn, lock)
        job = _JobContext(
            request=request,
            fetched=fetched,
            choice=choice,
            work=work,
            destination=_album_destination(request, fetched, choice, in_collection),
            in_collection=in_collection,
            cover=cover,
            total=total,
            callbacks_lock=lock,
            reporter=_ProgressReporter(
                report, total, in_collection, searchable, lock
            ),
            notice=notice_locked,
            warn=warn_locked,
            on_review=on_review,
            cookie_source=request.cookie_source,
            retry_gate=_RetryGate(on_retry_update),
            cancel=cancel,
            source_order=order,
            soulseek_client=client,
            soulseek_ids=count(1),
            events=_TrackEvents(on_track, lock),
            on_source=on_source,
            on_queue_choice=on_queue_choice,
        )
        job.queue_gate = _QueueGate(job)

        return _collect_results(job)
    finally:
        if client is not None:
            client.close()



def _retry_request(retry: MusicRetry) -> MusicRequest:
    """Petición equivalente a la del trabajo original, para cookies y bitrate."""
    return MusicRequest(
        url=retry.release.url,
        output_dir=retry.output_dir,
        cookie_source=retry.cookie_source,
        mp3_bitrate=retry.mp3_bitrate,
        source_order=retry.source_order,
        soulseek=retry.soulseek,
    )


def _retry_cover(
    retry: MusicRetry,
    work: Path,
    warn: NoticeCallback,
    cancel: threading.Event | None,
) -> Path | None:
    """Portada persistente o la del lanzamiento, bajada a la carpeta temporal."""
    if retry.cover_path is not None and retry.cover_path.is_file():
        return retry.cover_path
    if not retry.cover_url:
        return None
    try:
        return web.fetch_to_file(retry.cover_url, work / "cover.jpg", cancel=cancel)
    except web.WebError as exc:
        if cancel is not None and cancel.is_set():
            raise JobError("cancelado") from exc
        warn("No se pudo bajar la portada; se sigue sin ella.")
        return None


def _retry_contexts(
    retry: MusicRetry, work: Path, cover: Path | None
) -> dict[int, _TrackContext]:
    """Contextos de las pistas que se reintentan, con sus etiquetas de siempre."""
    contexts: dict[int, _TrackContext] = {}
    for item in retry.tracks:
        track = retry.release.tracks[item.index - 1]
        contexts[item.index] = _TrackContext(
            track=track,
            index=item.index,
            total=len(retry.release.tracks),
            work=work,
            destination=retry.destination,
            tags=release.track_tags(retry.release, track, retry.choice),
            cover=cover,
        )
    return contexts


def _groups(retry: MusicRetry) -> list[tuple[str, tuple[str, ...], list[_TrackContext]]]:
    """Separa los reintentos por vía: enlaces, solo Soulseek y todas las fuentes."""
    links: list[RetryTrack] = []
    soulseek: list[RetryTrack] = []
    everywhere: list[RetryTrack] = []
    for item in retry.tracks:
        if item.mode == RETRY_LINK:
            links.append(item)
        elif item.mode == RETRY_SOULSEEK:
            soulseek.append(item)
        else:
            everywhere.append(item)
    return [
        (RETRY_LINK, (), links),
        (RETRY_SOULSEEK, (SOURCE_SOULSEEK,), soulseek),
        (RETRY_ALL, retry.source_order, everywhere),
    ]


def _remove_work(work: Path, warn: NoticeCallback) -> None:
    """Borra la carpeta temporal; si no puede, lo dice en vez de callarlo."""
    try:
        shutil.rmtree(work)
    except OSError as exc:
        warn(f"No se pudo borrar la carpeta temporal «{work.name}»: {exc}")


def _flac_after_retry(job: _JobContext, paths: list[Path]) -> list[Path]:
    """Recalcula la marca [FLAC] mirando todos los ficheros de la carpeta."""
    if not job.in_collection or not job.destination.is_dir():
        return paths
    files = [
        path
        for path in job.destination.iterdir()
        if path.is_file() and path.suffix.lower() in (_MP3_EXT, _FLAC_EXT)
    ]
    if not files:
        return paths
    moved = _mark_flac_folder(job, files)
    by_name = {path.name: path for path in moved}
    return [by_name.get(path.name, path) for path in paths]


def run_music_retry(
    retry: MusicRetry,
    on_progress: JobProgressCallback,
    *,
    on_review: ReviewCallback | None = None,
    on_notice: NoticeCallback | None = None,
    on_warning: NoticeCallback | None = None,
    on_retry_update: Callable[[], bool] | None = None,
    cancel: threading.Event | None = None,
    on_track: TrackCallback | None = None,
    on_source: SourceCallback | None = None,
    on_queue_choice: QueueChoiceCallback | None = None,
) -> list[Path]:
    """Reintenta solo esas pistas en la carpeta y con las etiquetas del original."""
    if not retry.tracks:
        return []
    notice = _notice_sender(on_notice)
    warn = _notice_sender(on_warning or on_notice)
    _ensure_not_cancelled(cancel)
    retry.output_dir.mkdir(parents=True, exist_ok=True)
    retry.destination.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=WORK_DIR_PREFIX, dir=retry.output_dir))
    client = None
    try:
        lock = threading.RLock()
        notice_locked = _locked(notice, lock)
        warn_locked = _locked(warn, lock)
        cover = _retry_cover(retry, work, warn_locked, cancel)
        contexts = _retry_contexts(retry, work, cover)
        request = _retry_request(retry)
        groups = [(mode, order, [contexts[t.index] for t in tracks])
                  for mode, order, tracks in _groups(retry) if tracks]
        if any(t.mode == RETRY_SOULSEEK for t in retry.tracks) and not _has_account(
            retry.soulseek
        ):
            raise JobError(
                "Configura la cuenta de Soulseek en la pestaña Spotify"
            )
        effective: list[tuple[str, tuple[str, ...], list[_TrackContext]]] = []
        for mode, order, selected in groups:
            if mode == RETRY_LINK:
                effective.append((mode, order, selected))
            else:
                effective.append(
                    (
                        mode,
                        _active_order(replace(request, source_order=order), warn_locked),
                        selected,
                    )
                )
        needs_soulseek = any(
            SOURCE_SOULSEEK in order for _mode, order, _contexts in effective
        ) or any(
            t.mode == RETRY_LINK
            and t.candidate is not None
            and t.candidate.source == SOURCE_SOULSEEK
            for t in retry.tracks
        )
        if needs_soulseek:
            client = soulseek.SoulseekClient(retry.soulseek)
        reporter = _ProgressReporter(
            on_progress,
            len(retry.tracks),
            retry.in_collection,
            bool(effective),
            lock,
        )
        job = _JobContext(
            request=request,
            fetched=retry.release,
            choice=retry.choice,
            work=work,
            destination=retry.destination,
            in_collection=retry.in_collection,
            cover=cover,
            total=len(retry.release.tracks),
            callbacks_lock=lock,
            reporter=reporter,
            notice=notice_locked,
            warn=warn_locked,
            on_review=on_review,
            cookie_source=request.cookie_source,
            retry_gate=_RetryGate(on_retry_update),
            cancel=cancel,
            source_order=retry.source_order,
            soulseek_client=client,
            soulseek_ids=count(1),
            events=_TrackEvents(on_track, lock),
            on_source=on_source,
            on_queue_choice=on_queue_choice,
        )
        job.queue_gate = _QueueGate(job)
        results: dict[int, Path] = {}
        for mode, order, selected in effective:
            if mode == RETRY_LINK:
                for context in selected:
                    item = next(
                        t for t in retry.tracks if t.index == context.index
                    )
                    try:
                        results[context.index] = _download_candidate(
                            job, context, item.candidate
                        )
                    except _TRACK_ERRORS as exc:
                        _raise_if_cancelled(exc, cancel)
                        _mark_failed(job, context.index, str(exc))
                        warn_locked(_failure_message(context, exc))
                continue
            results.update(
                _download_selected(job, selected, order, use_source_url=False)
            )
        _ensure_not_cancelled(cancel)
        paths = _flac_after_retry(
            job, [results[index] for index in sorted(results)]
        )
        reporter.finish(len(paths))
        return paths
    finally:
        if client is not None:
            client.close()
        _remove_work(work, warn)


def run_music_job(
    request: MusicRequest,
    on_progress: JobProgressCallback,
    *,
    on_confirm: ConfirmCallback | None = None,
    on_confirm_playlist: PlaylistCallback | None = None,
    on_review: ReviewCallback | None = None,
    on_notice: NoticeCallback | None = None,
    on_warning: NoticeCallback | None = None,
    on_retry_update: Callable[[], bool] | None = None,
    cancel: threading.Event | None = None,
    on_track: TrackCallback | None = None,
    on_source: SourceCallback | None = None,
    on_queue_choice: QueueChoiceCallback | None = None,
    on_release: Callable[[Release, ReleaseChoice], None] | None = None,
) -> list[Path]:
    """Ejecuta la descarga del lanzamiento y devuelve las rutas finales en orden.

    `on_track` y `on_source` dan el estado de cada pista y de cada fuente; con ellos,
    `on_notice` deja de contar lo que esas filas ya dicen. `on_queue_choice` decide
    entre esperar en la cola de Soulseek o usar la alternativa; se llama como mucho
    una vez, desde el hilo del trabajo; sin él se espera. Durante esa pregunta el lote
    sigue en un hilo auxiliar, desde el que llegan `on_progress` y `on_track`.
    """
    notice = _notice_sender(on_notice)
    # Sin on_warning, las advertencias van por on_notice.
    warn = _notice_sender(on_warning or on_notice)

    _ensure_not_cancelled(cancel)
    fetched = _fetch_release(request, notice)
    _ensure_not_cancelled(cancel)
    _announce_release(fetched, notice)

    request.output_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=WORK_DIR_PREFIX, dir=request.output_dir))
    try:
        return _process(
            request,
            fetched,
            work,
            on_progress,
            notice,
            warn=warn,
            on_confirm=on_confirm,
            on_confirm_playlist=on_confirm_playlist,
            on_review=on_review,
            on_retry_update=on_retry_update,
            cancel=cancel,
            on_track=on_track,
            on_source=on_source,
            on_queue_choice=on_queue_choice,
            on_release=on_release,
        )
    finally:
        _remove_work(work, warn)
