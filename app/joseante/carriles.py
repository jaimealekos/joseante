"""Carriles de búsqueda y descarga: un servicio a la vez que los demás.

Cada carril agrupa las fuentes de un mismo servidor (Soulseek; YouTube Music y
YouTube; SoundCloud; Bandcamp) y busca y descarga en paralelo con los otros.
Una pista no espera a las demás: baja de la primera fuente de su orden que ya
tiene coincidencia segura y cuyas fuentes anteriores han terminado de buscarla.
El motor no toca la red: la búsqueda y la descarga se inyectan como callbacks.
"""

import re
import threading
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .finder import TrackCallback
from .jobevents import (
    PHASE_FOUND,
    PHASE_REVIEW,
    PHASE_SEARCHING,
    SOURCE_DONE,
    SOURCE_TRYING,
    SourceCallback,
    SourceUpdate,
)
from .trackmatch import (
    LEVEL_DOUBT,
    LEVEL_SURE,
    SOURCE_BANDCAMP,
    SOURCE_LABELS,
    SOURCE_SOULSEEK,
    SOURCE_SOUNDCLOUD,
    SOURCE_YOUTUBE,
    SOURCE_YTMUSIC,
    Candidate,
    Match,
    merge,
)

LANE_SOULSEEK = SOURCE_SOULSEEK
LANE_YOUTUBE = "youtube"
LANE_SOUNDCLOUD = SOURCE_SOUNDCLOUD
LANE_BANDCAMP = SOURCE_BANDCAMP

# Fuentes que comparten servidor y cookies, en el orden relativo de `source_order`.
LANE_SOURCES = {
    LANE_SOULSEEK: (SOURCE_SOULSEEK,),
    LANE_YOUTUBE: (SOURCE_YTMUSIC, SOURCE_YOUTUBE),
    LANE_SOUNDCLOUD: (SOURCE_SOUNDCLOUD,),
    LANE_BANDCAMP: (SOURCE_BANDCAMP,),
}

# Búsquedas y descargas simultáneas por carril (contrato de carriles).
SOULSEEK_PARALLEL_SEARCHES = 4
SOULSEEK_PARALLEL_DOWNLOADS = 4
YOUTUBE_PARALLEL_SEARCHES = 1
YOUTUBE_PARALLEL_DOWNLOADS = 2
SOUNDCLOUD_PARALLEL_SEARCHES = 1
SOUNDCLOUD_PARALLEL_DOWNLOADS = 2
BANDCAMP_PARALLEL_SEARCHES = 1
BANDCAMP_PARALLEL_DOWNLOADS = 2

# Puesto en la cola del par que se conserva sin límite de espera.
QUEUE_PLACE_KEEP = 3
# Candidatos seguros que se prueban por fuente, en orden.
MAX_SURE_ATTEMPTS = 3
BOARD_WAIT_SECONDS = 0.05  # espera corta cuando no hay trabajo que hacer
SHORT_ERROR_LENGTH = 80  # caracteres del motivo que cabe en una fila

# Marcas del texto de yt-dlp: un fallo definitivo no se reintenta.
DEFINITIVE_ERROR_MARKERS = (
    "drm",
    "protección de rm",
    "proteccion de rm",
    "private video",
    "vídeo privado",
    "video privado",
    "deleted",
    "borrado",
    "not available in your country",
    "no disponible en tu país",
    "no disponible en tu pais",
    "unsupported url",
)
# Marcas de un fallo pasajero: se reintenta una vez el mismo candidato.
TRANSIENT_ERROR_MARKERS = (
    "timeout",
    "timed out",
    "temporary",
    "temporal",
    "network",
    "connection",
    "sin red",
    "reset",
)

_HTTP_CODE = re.compile(r"\b(404|410|403)\b")

CLASS_DEFINITIVE = "definitive"
CLASS_TRANSIENT = "transient"
CLASS_OTHER = "other"

ProgressCallback = Callable[[float], None]
PhaseCallback = Callable[..., None]
# (fuente, índices, on_track) -> matches por índice
SearchCallback = Callable[[str, list[int], TrackCallback], dict[int, list[Match]]]
# (índice, candidato, intento, intentos, (base, hay alternativa), alternativas)
# -> ruta
DownloadCallback = Callable[
    [int, Candidate, int, int, Callable[[], tuple[float, bool]], Callable[[], list[Match]]],
    Path,
]


class CandidateRejected(Exception):
    """El propio descargador descarta el candidato y pasa al siguiente."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


class DownloadFailed(Exception):
    """Fallo esperado de una descarga; el carril prueba el siguiente candidato."""


@dataclass(frozen=True)
class TrackSpec:
    """Pista que los carriles tienen que resolver."""

    index: int          # número de orden en el trabajo, desde 1
    total: int
    title: str
    artist: str
    duration: float
    stream_url: str = ""
    source_url: str = ""  # enlace propio (SoundCloud, YouTube Music)
    source: str = ""      # fuente de `source_url`


@dataclass(frozen=True)
class Lane:
    """Un carril y sus límites."""

    name: str
    sources: tuple[str, ...]
    searches: int
    downloads: int


@dataclass(frozen=True)
class LaneResult:
    """Resultado del trabajo de los carriles."""

    paths: dict[int, Path]
    matches: dict[int, tuple[Match, ...]]
    failures: dict[int, str]   # seguras que se probaron y no bajaron
    pending: dict[int, str]    # motivo de revisión de las que no tienen segura


def classify_error(text: str) -> str:
    """Clase de un fallo de descarga a partir del texto de yt-dlp."""
    lower = (text or "").lower()
    for marker in DEFINITIVE_ERROR_MARKERS:
        if marker in lower:
            return CLASS_DEFINITIVE
    code = _HTTP_CODE.search(lower)
    if code is not None:
        return CLASS_TRANSIENT if code.group(1) == "403" else CLASS_DEFINITIVE
    for marker in TRANSIENT_ERROR_MARKERS:
        if marker in lower:
            return CLASS_TRANSIENT
    return CLASS_OTHER


def wait_limit(base: float, place: int, received: int, alternative: bool) -> float:
    """Tope de espera de un candidato de Soulseek (0 = sin límite).

    Con bytes recibidos el tope es `base` contado desde el último byte (la espera
    se reinicia al recibir, así que mientras lleguen datos nunca se corta). Un
    puesto conocido y bajo se espera sin límite; con un puesto alto se conserva
    el turno si no hay alternativa. Sin respuesta del par (puesto desconocido y
    sin bytes) se corta siempre al vencer `base`.
    """
    if received > 0:
        return base
    if 0 <= place <= QUEUE_PLACE_KEEP:
        return 0.0
    if place < 0:
        return base
    return base if alternative else 0.0


def short_error(text: str) -> str:
    """Motivo corto para la fila de una pista."""
    lower = (text or "").lower()
    if "drm" in lower or "protección de rm" in lower or "proteccion de rm" in lower:
        return "DRM"
    if "private video" in lower or "vídeo privado" in lower or "video privado" in lower:
        return "vídeo privado"
    if "deleted" in lower or "borrado" in lower:
        return "borrado"
    if "país" in lower or "pais" in lower or "country" in lower:
        return "no disponible en el país"
    if "unsupported url" in lower:
        return "Unsupported URL"
    found = _HTTP_CODE.search(lower)
    if found is not None:
        return found.group(1)
    text = " ".join((text or "").split())
    return text.split(". ", 1)[0][:SHORT_ERROR_LENGTH]


def lane_of(source: str) -> str:
    """Nombre del carril de una fuente."""
    for name, sources in LANE_SOURCES.items():
        if source in sources:
            return name
    return source


def lanes_for(
    order: tuple[str, ...],
    *,
    with_bandcamp: bool = False,
    extra_sources: tuple[str, ...] = (),
) -> tuple[Lane, ...]:
    """Carriles de las fuentes activas, con sus fuentes en el orden del usuario.

    `extra_sources` añade el carril de una pista con enlace propio aunque su
    fuente no esté activa; ese carril no buscará, solo bajará el enlace.
    """
    names: list[str] = []
    for source in order:
        name = lane_of(source)
        if name not in names:
            names.append(name)
    for source in extra_sources:
        name = lane_of(source)
        if name not in names:
            names.append(name)
    if with_bandcamp and LANE_BANDCAMP not in names:
        names.append(LANE_BANDCAMP)
    lanes = []
    for name in names:
        sources = tuple(source for source in order if source in LANE_SOURCES[name])
        if not sources:
            sources = tuple(
                source for source in extra_sources if source in LANE_SOURCES[name]
            )
        if not sources:
            sources = LANE_SOURCES[name]
        if name == LANE_SOULSEEK:
            searches, downloads = (
                SOULSEEK_PARALLEL_SEARCHES,
                SOULSEEK_PARALLEL_DOWNLOADS,
            )
        elif name == LANE_YOUTUBE:
            searches, downloads = YOUTUBE_PARALLEL_SEARCHES, YOUTUBE_PARALLEL_DOWNLOADS
        elif name == LANE_SOUNDCLOUD:
            searches, downloads = (
                SOUNDCLOUD_PARALLEL_SEARCHES,
                SOUNDCLOUD_PARALLEL_DOWNLOADS,
            )
        else:
            searches, downloads = (
                BANDCAMP_PARALLEL_SEARCHES,
                BANDCAMP_PARALLEL_DOWNLOADS,
            )
        lanes.append(Lane(name, sources, searches, downloads))
    return tuple(lanes)


def _untried_matches(
    matches: list[Match], tried: set[tuple], order: tuple[str, ...]
) -> list[Match]:
    """Seguros sin probar, por prioridad y con el tope por fuente."""
    sure = [
        match
        for match in matches
        if match.level == LEVEL_SURE and _candidate_key(match.candidate) not in tried
    ]
    limited: list[Match] = []
    seen: dict[str, int] = {}
    tried_count: dict[str, int] = {}
    for key in tried:
        tried_count[key[0]] = tried_count.get(key[0], 0) + 1
    for match in sure:
        source = match.candidate.source
        if seen.get(source, 0) + tried_count.get(source, 0) >= MAX_SURE_ATTEMPTS:
            continue
        seen[source] = seen.get(source, 0) + 1
        limited.append(match)

    def key(match: Match) -> tuple[int, int]:
        source = match.candidate.source
        position = order.index(source) if source in order else len(order)
        return (position, limited.index(match))

    return sorted(limited, key=key)


def lane_should_search(
    *,
    source: str,
    lane_sources: tuple[str, ...],
    order: tuple[str, ...],
    matches: list[Match],
    searched: set[str],
    downloading: bool,
    finished: bool,
    stream_url: str,
    source_url: str = "",
    tried: set[tuple] | None = None,
) -> bool:
    """¿Ese carril debe buscar la pista en esa fuente?

    No busca si la pista ya está lista o bajando, si esa fuente ya la buscó o
    si una fuente anterior del mismo carril ya tiene una segura sin probar. Una
    segura en un carril de prioridad mayor no la detiene: si ese candidato falla,
    la alternativa ya estará encontrada.
    """
    if source not in order:
        return False
    if finished or downloading or stream_url or source_url or source in searched:
        return False
    tried = tried or set()
    untried = _untried_matches(matches, tried, order)
    for earlier in lane_sources:
        if earlier == source:
            break
        if any(match.candidate.source == earlier for match in untried):
            return False
    return True


def _candidate_key(candidate: Candidate) -> tuple[str, str, str, str]:
    """Identidad de un candidato para saber si ya se probó."""
    return (candidate.source, candidate.url, candidate.user, candidate.remote_path)


class _Track:
    """Estado de una pista dentro del tablero."""

    def __init__(self, spec: TrackSpec) -> None:
        self.spec = spec
        self.matches: list[Match] = []
        self.searched: set[str] = set()
        self.tried: set[tuple] = set()
        self.downloading = False
        self.finished = False
        self.path: Path | None = None
        self.last_error = ""
        self.last_failed_source = ""
        self.transient_retried: set[tuple] = set()

    def add(self, new: list[Match]) -> None:
        """Funde matches nuevos con los que ya tenía."""
        self.matches = merge(self.matches, new)

    def untried(self, order: tuple[str, ...]) -> list[Match]:
        """Matches seguros sin probar, por prioridad de fuente y orden de rank."""
        return _untried_matches(self.matches, self.tried, order)

    def has_sure_from(self, source: str) -> bool:
        """¿Tiene coincidencia segura de esa fuente, probada o no?"""
        return any(
            match.level == LEVEL_SURE and match.candidate.source == source
            for match in self.matches
        )

    def untried_from(self, source: str) -> bool:
        """¿Tiene coincidencia segura de esa fuente sin probar?"""
        return any(
            match.level == LEVEL_SURE
            and match.candidate.source == source
            and _candidate_key(match.candidate) not in self.tried
            for match in self.matches
        )

    def tried_from(self, source: str) -> int:
        """Candidatos de esa fuente ya probados."""
        return sum(1 for key in self.tried if key[0] == source)

    def sure_any(self) -> bool:
        """¿Ha habido alguna coincidencia segura, aunque fallara?"""
        return any(match.level == LEVEL_SURE for match in self.matches)

    def doubt_any(self) -> bool:
        """¿Hay al menos un candidato dudoso?"""
        return any(match.level == LEVEL_DOUBT for match in self.matches)


class _Board:
    """Estado compartido por los hilos de búsqueda y de descarga."""

    def __init__(
        self,
        specs: list[TrackSpec],
        order: tuple[str, ...],
        *,
        cancel: threading.Event | None,
        on_phase: PhaseCallback | None,
        on_source: SourceCallback | None,
        on_step: ProgressCallback | None,
    ) -> None:
        self.order = order
        self.cancel = cancel
        self.on_phase = on_phase
        self.on_source = on_source
        self.on_step = on_step
        # Fuentes de cada carril, en el orden del usuario.
        self.lane_sources = {
            source: lane.sources for lane in lanes_for(order) for source in lane.sources
        }
        self.tracks = {spec.index: _Track(spec) for spec in specs}
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.error: BaseException | None = None
        self.errors: list[BaseException] = []

    # --- avisos -----------------------------------------------------------

    def emit_phase(self, index: int, phase: str, **fields) -> None:
        """Pasa una fase de la pista a quien escuche, si hay alguien."""
        if self.on_phase is not None:
            self.on_phase(index, phase, **fields)

    def emit_source(self, update: SourceUpdate) -> None:
        """Pasa el estado de una fuente."""
        if self.on_source is not None:
            self.on_source(update)

    def step(self) -> None:
        """Avisa de la parte de búsqueda hecha para que se pinte la barra."""
        if self.on_step is not None:
            self.on_step(self.search_done_fraction())

    def cancelled(self) -> bool:
        """¿Se ha pedido cancelar?"""
        return self.cancel is not None and self.cancel.is_set()

    # --- búsqueda ---------------------------------------------------------

    def search_targets(self, lane: Lane, source: str) -> list[int]:
        """Pistas que esa fuente del carril aún puede resolver."""
        found: list[int] = []
        for track in self.tracks.values():
            if lane_should_search(
                source=source,
                lane_sources=lane.sources,
                order=self.order,
                matches=track.matches,
                searched=track.searched,
                downloading=track.downloading,
                finished=track.finished,
                stream_url=track.spec.stream_url,
                source_url=track.spec.source_url,
                tried=track.tried,
            ):
                found.append(track.spec.index)
        return found

    def mark_searching(self, indexes: list[int]) -> None:
        """Pone en ``buscando`` las filas que aún no tienen estado de búsqueda."""
        for index in indexes:
            track = self.tracks[index]
            if track.finished or track.downloading:
                continue
            if not track.matches:
                self.emit_phase(index, PHASE_SEARCHING)

    def merge_search(
        self, source: str, found: dict[int, list[Match]], targets: list[int]
    ) -> None:
        """Guarda lo que ha dado una fuente y la da por buscada en esas pistas."""
        for index in targets:
            track = self.tracks[index]
            if track.finished or track.downloading:
                continue
            track.add(found.get(index, []))
            track.searched.add(source)
            if track.untried_from(source):
                match = next(
                    (
                        match
                        for match in track.untried(self.order)
                        if match.candidate.source == source
                    ),
                    None,
                )
                if match is None:
                    continue
                fields: dict = {"source": source, "url": match.candidate.url}
                if track.last_error and track.last_failed_source != source:
                    fields["error"] = (
                        f"{short_error(track.last_error)} en "
                        f"{SOURCE_LABELS[track.last_failed_source]} → "
                        f"{SOURCE_LABELS[source]}"
                    )
                    fields["attempt"] = len(track.tried) + 1
                    fields["attempts"] = len(track.untried(self.order)) + len(
                        track.tried
                    )
                self.emit_phase(index, PHASE_FOUND, **fields)
        self.step()

    def resolved(self) -> bool:
        """¿Todas las pistas tienen un desenlace?"""
        return all(track.finished for track in self.tracks.values())

    def source_settled(
        self, track: _Track, source: str, *, downloading: bool | None = None
    ) -> bool:
        """¿Esa fuente ya no va a buscar esta pista?

        Cuenta como resuelta si ya la buscó o si el carril no debe buscarla (y la
        pista no está bajando ni lista). Así nadie espera una búsqueda que no va
        a llegar. `downloading` permite evaluar una fuente como si la pista no
        estuviera bajando (lo necesita `has_alternative`, que corre durante la
        descarga).
        """
        if source in track.searched:
            return True
        return not lane_should_search(
            source=source,
            lane_sources=self.lane_sources.get(source, (source,)),
            order=self.order,
            matches=track.matches,
            searched=track.searched,
            downloading=track.downloading if downloading is None else downloading,
            finished=track.finished,
            stream_url=track.spec.stream_url,
            source_url=track.spec.source_url,
            tried=track.tried,
        )

    def any_source_pending(self, track: _Track) -> bool:
        """¿Queda alguna fuente activa que aún pueda buscar esta pista?"""
        if track.spec.stream_url or track.spec.source_url:
            return False
        return any(not self.source_settled(track, source) for source in self.order)

    def finalize(self) -> None:
        """Cierra las pistas que ya no pueden conseguir nada más.

        Al cerrarlas avisa en el momento de por qué van a revisión, sin esperar a
        que acabe el resto del trabajo (una pista lenta no debe dejar la fila en
        «buscando»).
        """
        for track in self.tracks.values():
            if track.finished or track.downloading:
                continue
            if track.spec.stream_url or track.spec.source_url:
                if not track.tried:
                    continue
            else:
                if track.untried(self.order):
                    continue
                if self.any_source_pending(track):
                    continue
            track.finished = True
            self._emit_review(track)
            self.step()

    def _emit_review(self, track: _Track) -> None:
        """Avisa de la revisión de una pista cerrada, con el motivo de `result()`."""
        if track.spec.stream_url or track.spec.source_url or track.sure_any():
            fields: dict = {"reason": "failed", "error": track.last_error}
        elif track.doubt_any():
            fields = {
                "reason": "doubt",
                "source": track.matches[0].candidate.source if track.matches else "",
                "url": "",
            }
        else:
            fields = {"reason": "missing", "source": "", "url": ""}
        self.emit_phase(track.spec.index, PHASE_REVIEW, **fields)

    # --- descarga ---------------------------------------------------------

    def eligible(self, track: _Track) -> Match | None:
        """Mejor candidato que ya puede bajar, si sus fuentes anteriores buscaron."""
        if track.finished or track.downloading:
            return None
        if track.spec.stream_url:
            return None
        untried = track.untried(self.order)
        if not untried:
            return None
        best = untried[0]
        position = self.order.index(best.candidate.source)
        if any(
            not self.source_settled(track, source)
            for source in self.order[:position]
        ):
            return None
        return best

    def take(self, lane: Lane) -> tuple[int, Candidate, int, int] | None:
        """Siguiente pista que le toca bajar a este carril."""
        for index in sorted(self.tracks):
            track = self.tracks[index]
            if track.spec.source_url:
                if track.finished or track.downloading or track.tried:
                    continue
                if lane.name != lane_of(track.spec.source):
                    continue
                candidate = Candidate(
                    source=track.spec.source,
                    url=track.spec.source_url,
                    title=track.spec.title,
                    artist=track.spec.artist,
                    duration=track.spec.duration,
                )
                track.downloading = True
                return index, candidate, 1, 1
            if track.spec.stream_url:
                if track.finished or track.downloading or track.tried:
                    continue
                if lane.name != LANE_BANDCAMP:
                    continue
                candidate = Candidate(
                    source=SOURCE_BANDCAMP,
                    url=track.spec.stream_url,
                    title=track.spec.title,
                    artist=track.spec.artist,
                    duration=track.spec.duration,
                    stream_url=track.spec.stream_url,
                )
                track.downloading = True
                return index, candidate, 1, 1
            match = self.eligible(track)
            if match is None:
                continue
            if lane_of(match.candidate.source) != lane.name:
                continue
            untried = track.untried(self.order)
            attempt = len(track.tried) + 1
            attempts = max(len(untried) + len(track.tried), attempt)
            track.downloading = True
            return index, match.candidate, attempt, attempts
        return None

    def settle(
        self, index: int, candidate: Candidate, path: Path | None, error: str
    ) -> None:
        """Recoge el resultado de una descarga."""
        track = self.tracks[index]
        track.downloading = False
        if path is not None:
            track.path = path
            track.finished = True
            self.step()
            return
        track.tried.add(_candidate_key(candidate))
        track.last_error = error
        track.last_failed_source = candidate.source
        untried = track.untried(self.order)
        if untried:
            best = untried[0]
            reason = short_error(error)
            if best.candidate.source == candidate.source:
                target = (
                    f"{SOURCE_LABELS[candidate.source]} (otro usuario)"
                    if candidate.source == SOURCE_SOULSEEK
                    else SOURCE_LABELS[candidate.source]
                )
            else:
                target = SOURCE_LABELS[best.candidate.source]
            self.emit_phase(
                index,
                PHASE_FOUND,
                source=best.candidate.source,
                url=best.candidate.url,
                error=f"{reason} en {SOURCE_LABELS[candidate.source]} → {target}",
                attempt=len(track.tried) + 1,
                attempts=max(len(untried) + len(track.tried), 1),
            )
        self.step()

    def has_alternative(self, index: int, candidate: Candidate) -> bool:
        """¿Hay otra salida si se abandona este candidato?"""
        track = self.tracks[index]
        key = _candidate_key(candidate)
        if any(
            _candidate_key(match.candidate) != key for match in track.untried(self.order)
        ):
            return True
        position = (
            self.order.index(candidate.source)
            if candidate.source in self.order
            else len(self.order)
        )
        return any(
            not self.source_settled(track, source, downloading=False)
            for source in self.order[position + 1 :]
        )

    def search_done_fraction(self) -> float:
        """Parte de la búsqueda hecha, contando cada fuente activa por pista."""
        if not self.tracks:
            return 1.0
        parts = 0.0
        for track in self.tracks.values():
            if (
                track.finished
                or track.spec.stream_url
                or track.spec.source_url
                or not self.order
            ):
                parts += 1.0
                continue
            parts += len(track.searched) / len(self.order)
        return parts / len(self.tracks)

    def result(self) -> LaneResult:
        """Resumen final para `music_job`."""
        paths: dict[int, Path] = {}
        matches: dict[int, tuple[Match, ...]] = {}
        failures: dict[int, str] = {}
        pending: dict[int, str] = {}
        for index, track in self.tracks.items():
            matches[index] = tuple(track.matches)
            if track.path is not None:
                paths[index] = track.path
            elif track.spec.stream_url or track.spec.source_url or track.sure_any():
                failures[index] = track.last_error
            elif track.doubt_any():
                pending[index] = "doubt"
            else:
                pending[index] = "missing"
        return LaneResult(paths, matches, failures, pending)


class _Engine:
    """Hilos de búsqueda y descarga sobre un tablero compartido."""

    def __init__(
        self,
        specs: list[TrackSpec],
        order: tuple[str, ...],
        lanes: tuple[Lane, ...],
        *,
        search: SearchCallback,
        download: DownloadCallback,
        on_phase: PhaseCallback | None,
        on_source: SourceCallback | None,
        on_step: ProgressCallback | None,
        soulseek_wait: float,
        cancel: threading.Event | None,
    ) -> None:
        self.board = _Board(
            specs,
            order,
            cancel=cancel,
            on_phase=on_phase,
            on_source=on_source,
            on_step=on_step,
        )
        self.lanes = lanes
        self.search = search
        self.download = download
        self.soulseek_wait = soulseek_wait
        self.cancel = cancel

    def run(self) -> LaneResult:
        """Arranca todos los carriles y espera a que no quede nada vivo."""
        self.board.step()
        threads = [
            threading.Thread(
                target=self._search_lane, args=(lane,), name="_search_lane", daemon=True
            )
            for lane in self.lanes
        ]
        for lane in self.lanes:
            threads.extend(
                threading.Thread(
                    target=self._download_lane,
                    args=(lane,),
                    name="_download_lane",
                    daemon=True,
                )
                for _ in range(lane.downloads)
            )
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if self.board.error is not None:
            if self.board.errors:
                raise self.board.error from self.board.errors[0]
            raise self.board.error
        return self.board.result()

    # --- hilos ------------------------------------------------------------

    def _remember(self, exc: BaseException) -> None:
        with self.board.cond:
            if self.board.error is None:
                self.board.error = exc
            elif exc is not self.board.error:
                self.board.errors.append(exc)
            self.board.cond.notify_all()

    def _search_lane(self, lane: Lane) -> None:
        try:
            while True:
                with self.board.cond:
                    if (
                        self.board.cancelled()
                        or self.board.resolved()
                        or self.board.error is not None
                    ):
                        return
                worked = False
                for source in lane.sources:
                    with self.board.cond:
                        if self.board.cancelled() or self.board.resolved():
                            return
                        targets = self.board.search_targets(lane, source)
                        if not targets:
                            continue
                        self.board.emit_source(
                            SourceUpdate(
                                source,
                                SOURCE_TRYING,
                                sum(
                                    1
                                    for t in self.board.tracks.values()
                                    if not t.finished
                                ),
                                0,
                            )
                        )
                        self.board.mark_searching(targets)

                    def on_track(index: int, matches: list[Match]) -> None:
                        with self.board.cond:
                            if self.board.cancelled():
                                return
                            self.board.merge_search(source, {index: matches}, [index])
                            self.board.cond.notify_all()

                    try:
                        if lane.name == LANE_SOULSEEK and len(targets) > 1:
                            self._search_each(source, targets, lane.searches, on_track)
                        else:
                            found = self.search(source, targets, on_track)
                            with self.board.cond:
                                remaining = [
                                    index
                                    for index in targets
                                    if source not in self.board.tracks[index].searched
                                ]
                                if remaining and not self.board.cancelled():
                                    self.board.merge_search(
                                        source, found, remaining
                                    )
                                self.board.cond.notify_all()
                    except BaseException as exc:  # se relanza en el hilo del trabajo
                        self._remember(exc)
                        return
                    with self.board.cond:
                        sure = sum(
                            1
                            for index in targets
                            if self.board.tracks[index].has_sure_from(source)
                        )
                        self.board.emit_source(
                            SourceUpdate(
                                source,
                                SOURCE_DONE,
                                sum(
                                    1
                                    for t in self.board.tracks.values()
                                    if not t.finished
                                ),
                                sure,
                            )
                        )
                        self.board.cond.notify_all()
                    worked = True
                if not worked:
                    with self.board.cond:
                        if (
                            self.board.resolved()
                            or self.board.cancelled()
                            or self.board.error is not None
                        ):
                            return
                        self.board.cond.wait(BOARD_WAIT_SECONDS)
        except BaseException as exc:
            self._remember(exc)

    def _search_each(
        self,
        source: str,
        targets: list[int],
        parallel: int,
        on_track: TrackCallback,
    ) -> None:
        """Busca cada pista por separado (Soulseek), hasta `parallel` a la vez."""
        with ThreadPoolExecutor(max_workers=max(parallel, 1)) as pool:
            futures = {
                pool.submit(self.search, source, [index], on_track): index
                for index in targets
            }
            for future in as_completed(futures):
                index = futures[future]
                try:
                    found = future.result()
                except CancelledError as exc:
                    raise _cancelled() from exc
                with self.board.cond:
                    if source not in self.board.tracks[index].searched:
                        self.board.merge_search(source, found, [index])
                    self.board.cond.notify_all()
                if self.board.cancelled():
                    for pending in futures:
                        pending.cancel()

    def _download_lane(self, lane: Lane) -> None:
        try:
            while True:
                with self.board.cond:
                    if self.board.cancelled() or self.board.error is not None:
                        return
                    self.board.finalize()
                    task = self.board.take(lane)
                    if task is None:
                        if self.board.resolved():
                            return
                        self.board.cond.wait(BOARD_WAIT_SECONDS)
                        continue
                    index, candidate, attempt, attempts = task
                path, error = self._download(index, candidate, attempt, attempts)
                with self.board.cond:
                    self.board.settle(index, candidate, path, error)
                    self.board.cond.notify_all()
        except BaseException as exc:
            self._remember(exc)

    def _download(
        self, index: int, candidate: Candidate, attempt: int, attempts: int
    ) -> tuple[Path | None, str]:
        """Intenta el candidato; un fallo pasajero se reintenta una sola vez."""

        def limit() -> tuple[float, bool]:
            with self.board.cond:
                alternative = self.board.has_alternative(index, candidate)
            return self.soulseek_wait, alternative

        def alternatives() -> list[Match]:
            with self.board.cond:
                untried = self.board.tracks[index].untried(self.board.order)
                key = _candidate_key(candidate)
                return [
                    match for match in untried if _candidate_key(match.candidate) != key
                ]

        for retry in (False, True):
            try:
                return (
                    self.download(
                        index,
                        candidate,
                        attempt,
                        attempts,
                        limit,
                        alternatives,
                    ),
                    "",
                )
            except CandidateRejected as exc:
                return None, str(exc)
            except DownloadFailed as exc:
                if self.board.cancelled():
                    return None, str(exc)
                key = _candidate_key(candidate)
                if not retry and classify_error(str(exc)) == CLASS_TRANSIENT:
                    with self.board.cond:
                        repeated = key in self.board.tracks[index].transient_retried
                        if not repeated:
                            self.board.tracks[index].transient_retried.add(key)
                    if not repeated:
                        continue
                return None, str(exc)


def run(
    specs: list[TrackSpec],
    order: tuple[str, ...],
    *,
    search: SearchCallback,
    download: DownloadCallback,
    on_phase: PhaseCallback | None = None,
    on_source: SourceCallback | None = None,
    on_step: ProgressCallback | None = None,
    soulseek_wait: float = 180.0,
    cancel: threading.Event | None = None,
) -> LaneResult:
    """Resuelve las pistas con un carril por servicio, todos en marcha.

    `search(source, indexes, on_track)` devuelve los matches de una fuente para esas
    pistas y llama a `on_track(index, matches)` en cuanto cada pista está buscada;
    `download(index, candidate, attempt, attempts, limit, alternatives)` baja y
    etiqueta una pista; `limit()` da `(base, hay alternativa)` para calcular la
    espera de Soulseek en cada sondeo y `alternatives()` los matches seguros que
    aún quedan para esa pista, sin contar el candidato en curso. Sin pistas,
    vuelve vacío.
    """
    if not specs:
        return LaneResult({}, {}, {}, {})
    if cancel is not None and cancel.is_set():
        raise _cancelled()
    with_stream = any(spec.stream_url for spec in specs)
    direct_sources = tuple(
        spec.source for spec in specs if spec.source_url and spec.source
    )
    lanes = lanes_for(order, with_bandcamp=with_stream, extra_sources=direct_sources)
    engine = _Engine(
        specs,
        order,
        lanes,
        search=search,
        download=download,
        on_phase=on_phase,
        on_source=on_source,
        on_step=on_step,
        soulseek_wait=soulseek_wait,
        cancel=cancel,
    )
    result = engine.run()
    if cancel is not None and cancel.is_set():
        raise _cancelled()
    return result


def _cancelled() -> Exception:
    from .pipeline import JobError

    return JobError("cancelado")
