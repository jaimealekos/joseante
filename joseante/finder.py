"""Búsqueda de audio para las pistas de un lanzamiento sin audio propio.

Recorre las fuentes en el orden pedido (YouTube Music, con su álbum y sus
canciones, YouTube, SoundCloud, Bandcamp y Soulseek), cada una sobre las pistas sin
`stream_url` que aún no tienen coincidencia segura. Clasifica los candidatos con
`trackmatch` y resume el resultado por pista en segura, dudosa o no encontrada.
Las funciones de búsqueda se inyectan en `Sources`.
"""

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable

from . import bandcamp, web, ytmusic, ytmatch
from .pipeline import JobError
from .release import (
    KIND_ALBUM,
    KIND_PLAYLIST,
    KIND_TRACK,
    SERVICE_BANDCAMP,
    Release,
    ReleaseChoice,
    ReleaseTrack,
    detect_service,
)
from .slsk_match import rank_album, rank_track
from .soulseek import SoulseekClient, SoulseekError
from .trackmatch import (
    LEVEL_SURE,
    SOURCE_BANDCAMP,
    SOURCE_LABELS,
    SOURCE_MANUAL,
    SOURCE_SOULSEEK,
    SOURCE_SOUNDCLOUD,
    SOURCE_YOUTUBE,
    SOURCE_YTMUSIC,
    AlbumHit,
    Candidate,
    Match,
    build_query,
    classify,
    clean_title,
    first_artist,
    match_album,
    merge,
    norm,
    pick_album,
)

MAX_CANDIDATES = 5  # candidatos que se guardan por pista
SOUNDCLOUD_RESULTS = 5  # canciones que se piden a SoundCloud
MAX_CONSECUTIVE_FAILURES = 2  # fallos seguidos que desactivan una fuente
MIN_ALBUM_TRACKS = 2  # pistas mínimas para buscar el álbum entero
ALBUM_SEARCH_SECONDS = 20  # duración de la búsqueda de un disco en Soulseek
TRACK_SEARCH_SECONDS = 12  # duración de la búsqueda de una pista en Soulseek
SOULSEEK_PARALLEL = 4  # búsquedas de pista simultáneas en Soulseek

DEFAULT_ORDER = (SOURCE_YTMUSIC, SOURCE_YOUTUBE, SOURCE_SOUNDCLOUD, SOURCE_BANDCAMP)

STATUS_SURE = "sure"  # hay al menos un candidato seguro
STATUS_DOUBT = "doubt"  # solo candidatos dudosos
STATUS_MISSING = "missing"  # ningún candidato

_LABEL_YTMUSIC = SOURCE_LABELS[SOURCE_YTMUSIC]
_LABEL_YOUTUBE = SOURCE_LABELS[SOURCE_YOUTUBE]
_LABEL_SOUNDCLOUD = SOURCE_LABELS[SOURCE_SOUNDCLOUD]
_LABEL_BANDCAMP = SOURCE_LABELS[SOURCE_BANDCAMP]
_LABEL_SOULSEEK = SOURCE_LABELS[SOURCE_SOULSEEK]

# Fallos que se toleran como "esa fuente no respondió".
_SEARCH_ERRORS = (
    ytmusic.YTMusicError,
    ytmatch.MatchError,
    bandcamp.BandcampError,
    web.WebError,
    SoulseekError,
)
_SOULSEEK_CANCELLED = "cancelled"
# Códigos de Soulseek que no se arreglan reintentando: desactivan al primer fallo.
_SOULSEEK_FATAL_CODES = frozenset(
    {"credentials", "kicked", "no_bridge", "port", "bridge_died"}
)
_EXPECTED_DISC = 1  # disco de las pistas esperadas: el lanzamiento no distingue discos


@dataclass(frozen=True)
class Resolution:
    """Resultado de la búsqueda de una pista del lanzamiento."""

    index: int  # número de orden de la pista en el lanzamiento, desde 1
    status: str  # STATUS_*
    matches: tuple[Match, ...]  # ordenados con trackmatch.rank; como mucho MAX_CANDIDATES


@dataclass(frozen=True)
class Sources:
    """Funciones de búsqueda; se inyectan dobles en las pruebas."""

    search_albums: Callable[[str], list[AlbumHit]]
    album_tracks: Callable[[str], list[Candidate]]
    search_songs: Callable[[str], list[Candidate]]
    search_youtube: Callable[[str], list[Candidate]]
    search_soundcloud: Callable[[str], list[Candidate]]
    search_bandcamp: Callable[[str], list[Candidate]]
    # (artista, álbum, pistas) -> matches por pista
    soulseek_album: (
        Callable[[str, str, list[tuple[str, str, float]]], list[list[Match]]] | None
    ) = None
    # (artista, título, duración) -> matches
    soulseek_track: Callable[[str, str, float], list[Match]] | None = None


ProgressCallback = Callable[[int, int], None]  # (pistas con coincidencia segura, total a resolver)
NoticeCallback = Callable[[str], None]
TrackCallback = Callable[[int, list[Match]], None]  # (índice, matches de esa fuente)


class SoulseekFinder:
    """Búsquedas de `finder` sobre un `SoulseekClient`."""

    def __init__(
        self,
        client: SoulseekClient,
        quality: str,
        cancel: threading.Event | None = None,
    ) -> None:
        self._client = client
        self._quality = quality
        self._cancel = cancel

    def album(
        self, artist: str, album: str, tracks: list[tuple[str, str, float]]
    ) -> list[list[Match]]:
        """Busca el disco entero y devuelve los matches de cada pista."""
        expected = [
            {
                "disco": _EXPECTED_DISC,
                "numero": number,
                "titulo": title,
                "duracion": round(duration * 1000),  # el puente la espera en ms
            }
            for number, (_, title, duration) in enumerate(tracks, start=1)
        ]
        result = self._client.search(
            f"{first_artist(artist)} {clean_title(album)}".strip(),
            ALBUM_SEARCH_SECONDS,
            expected=expected,
            variants=True,
            cancel=self._cancel,
        )
        return rank_album(result.sources, tracks, self._quality)

    def track(self, artist: str, title: str, duration: float) -> list[Match]:
        """Busca una pista suelta y devuelve sus matches ordenados."""
        result = self._client.search(
            build_query(artist, title), TRACK_SEARCH_SECONDS, cancel=self._cancel
        )
        return rank_track(result.sources, artist, title, duration, self._quality)


def default_sources(
    cancel: threading.Event | None = None, soulseek: SoulseekFinder | None = None
) -> Sources:
    """Fuentes reales; `cancel` se pasa a las búsquedas que lo admiten."""
    return Sources(
        search_albums=ytmusic.search_albums,
        album_tracks=ytmusic.album_tracks,
        search_songs=ytmusic.search_songs,
        search_youtube=lambda query: ytmatch.search(
            ytmatch.PREFIX_YOUTUBE, query, cancel=cancel
        ),
        search_soundcloud=lambda query: ytmatch.search(
            ytmatch.PREFIX_SOUNDCLOUD, query, results=SOUNDCLOUD_RESULTS, cancel=cancel
        ),
        search_bandcamp=bandcamp.search_tracks,
        soulseek_album=soulseek.album if soulseek is not None else None,
        soulseek_track=soulseek.track if soulseek is not None else None,
    )


def _ensure_not_cancelled(cancel: threading.Event | None) -> None:
    """Lanza ``JobError`` si la cancelación está activada."""
    if cancel is not None and cancel.is_set():
        raise JobError("cancelado")


def _is_cancelled(exc: Exception, cancel: threading.Event | None) -> bool:
    """¿El fallo de una fuente se debe a la cancelación del trabajo?"""
    if cancel is not None and cancel.is_set():
        return True
    if isinstance(exc, SoulseekError):
        return exc.code == _SOULSEEK_CANCELLED
    return isinstance(exc, ytmatch.MatchError) and str(exc) == "cancelado"


def _is_fatal(exc: Exception) -> bool:
    """¿El fallo inutiliza la fuente para el resto del trabajo?"""
    return isinstance(exc, SoulseekError) and exc.code in _SOULSEEK_FATAL_CODES


class _SourceState:
    """Fallos consecutivos de una fuente, para dejar de consultarla."""

    def __init__(self) -> None:
        self.failures = 0
        self.warned = False
        self.disabled = False
        self.reason = ""  # por qué quedó desactivada
        self._lock = threading.Lock()

    def succeed(self) -> None:
        """Reinicia la racha de fallos tras una respuesta correcta."""
        with self._lock:
            self.failures = 0

    def fail(
        self, label: str, exc: Exception, on_warning: NoticeCallback
    ) -> None:
        """Cuenta el fallo; avisa la primera vez y desactiva si no tiene arreglo."""
        with self._lock:
            self.failures += 1
            first = not self.warned
            if first:
                self.warned = True
            if self.failures >= MAX_CONSECUTIVE_FAILURES or _is_fatal(exc):
                self.disabled = True
                self.reason = str(exc)
        if first:
            on_warning(
                f"{label} no respondió ({exc}); se sigue con las demás fuentes."
            )


@dataclass
class _Search:
    """Estado de la búsqueda de un lanzamiento, compartido por las fuentes."""

    fetched: Release
    choice: ReleaseChoice
    infos: dict[int, tuple[str, str, float]]
    matches: dict[int, list[Match]]
    sources: Sources
    states: dict[str, _SourceState]
    warn: NoticeCallback
    cancel: threading.Event | None
    on_progress: ProgressCallback | None
    source: str = ""  # id de la fuente que se está recorriendo
    reported: int = -1  # último `done` enviado a `on_progress`
    on_track: TrackCallback | None = None
    notified: set[int] = field(default_factory=set)

    def notify(self, index: int) -> None:
        """Avisa una sola vez de que esa pista ya está buscada en esta fuente."""
        if self.on_track is None or index in self.notified:
            return
        self.notified.add(index)
        self.on_track(index, list(self.matches.get(index, [])))

    def pending(self) -> list[int]:
        """Pistas aún sin coincidencia segura, en orden."""
        return [index for index, found in self.matches.items() if not _has_sure(found)]

    def add(self, index: int, new: list[Match]) -> None:
        """Funde matches nuevos con los que ya tiene la pista."""
        self.matches[index] = merge(self.matches[index], new)

    def report(self) -> None:
        """Avisa de las pistas seguras si el número ha cambiado."""
        self._send(len(self.matches) - len(self.pending()))

    def finish(self) -> None:
        """Último aviso: la búsqueda ha terminado, con o sin todas seguras."""
        self._send(len(self.matches))

    def _send(self, done: int) -> None:
        if self.on_progress is not None and done != self.reported:
            self.on_progress(done, len(self.matches))
        self.reported = done

    def fail(self, label: str, exc: Exception) -> None:
        """Registra el fallo de una fuente, o cancela si se debe a la cancelación."""
        if _is_cancelled(exc, self.cancel):
            raise JobError("cancelado") from exc
        self.states[label].fail(label, exc, self.warn)

    def ask(self, label: str, run: Callable[[], list]) -> list:
        """Ejecuta una búsqueda; un fallo tolerado cuenta como lista vacía."""
        _ensure_not_cancelled(self.cancel)
        state = self.states[label]
        if state.disabled:
            return []
        try:
            result = run()
        except _SEARCH_ERRORS as exc:
            self.fail(label, exc)
            return []
        state.succeed()
        return result


def _has_sure(matches: list[Match]) -> bool:
    """¿Alguno de los matches ya es seguro?"""
    return any(match.level == LEVEL_SURE for match in matches)


def _wants_album(search: _Search) -> bool:
    """¿Se busca el disco entero? Solo en álbumes con varias pistas pendientes."""
    return (
        search.fetched.kind == KIND_ALBUM
        and len(search.pending()) >= MIN_ALBUM_TRACKS
    )


def _album_pass(search: _Search) -> None:
    """Busca el álbum entero en YouTube Music y reparte sus pistas."""
    choice = search.choice
    sources = search.sources
    query = f"{first_artist(choice.artist)} {clean_title(choice.album)}".strip()
    hits = search.ask(_LABEL_YTMUSIC, lambda: sources.search_albums(query))
    indexes = search.pending()
    tracks = [search.infos[index] for index in indexes]
    for hit in pick_album(hits, choice.artist, choice.album):
        candidates = search.ask(
            _LABEL_YTMUSIC, lambda browse_id=hit.browse_id: sources.album_tracks(browse_id)
        )
        found = match_album(tracks, candidates)
        sure = False
        for index, match in zip(indexes, found):
            if match is None:
                continue
            search.add(index, [match])
            sure = sure or match.level == LEVEL_SURE
        if sure:
            break
    for index in indexes:
        if _has_sure(search.matches[index]):
            search.notify(index)
    search.report()


def _query_pass(
    search: _Search,
    label: str,
    queries: Callable[[str, str], list[str]],
    run: Callable[[str], list[Candidate]],
) -> None:
    """Consulta una fuente por cada pista pendiente hasta hallar un seguro."""
    for index in search.pending():
        artist, title, duration = search.infos[index]
        for query in queries(artist, title):
            if _has_sure(search.matches[index]):
                break
            candidates = search.ask(label, lambda text=query: run(text))
            search.add(
                index,
                [
                    match
                    for candidate in candidates
                    if (match := classify(candidate, artist, title, duration)) is not None
                ],
            )
        search.notify(index)
        search.report()


def _plain_query(artist: str, title: str) -> list[str]:
    """Consulta única con artista y título."""
    return [build_query(artist, title)]


def _ytmusic_pass(search: _Search) -> None:
    """YouTube Music: el disco entero si procede y luego canción a canción."""
    if _wants_album(search):
        _album_pass(search)
    _query_pass(search, _LABEL_YTMUSIC, _plain_query, search.sources.search_songs)


def _youtube_pass(search: _Search) -> None:
    """YouTube: con «audio» y, salvo en playlist, con el nombre del álbum."""
    album = clean_title(search.choice.album)
    use_album = (
        search.fetched.kind != KIND_PLAYLIST and bool(search.choice.album.strip())
    )

    def queries(artist: str, title: str) -> list[str]:
        result = [build_query(artist, title, suffix="audio")]
        if use_album and norm(album) != norm(clean_title(title)):
            result.append(build_query(artist, title, suffix=album))
        return result

    _query_pass(search, _LABEL_YOUTUBE, queries, search.sources.search_youtube)


def _soundcloud_pass(search: _Search) -> None:
    """SoundCloud: consulta por pista."""
    _query_pass(
        search, _LABEL_SOUNDCLOUD, _plain_query, search.sources.search_soundcloud
    )


def _bandcamp_pass(search: _Search) -> None:
    """Bandcamp: consulta por pista."""
    _query_pass(search, _LABEL_BANDCAMP, _plain_query, search.sources.search_bandcamp)


def _soulseek_album_pass(search: _Search) -> None:
    """Busca el disco entero en Soulseek y funde lo hallado por pista."""
    run = search.sources.soulseek_album
    choice = search.choice
    indexes = search.pending()
    tracks = [search.infos[index] for index in indexes]
    found = search.ask(
        _LABEL_SOULSEEK, lambda: run(choice.artist, choice.album, tracks)
    )
    for index, new in zip(indexes, found):
        search.add(index, new)
    for index in indexes:
        if _has_sure(search.matches[index]):
            search.notify(index)
    search.report()


def _soulseek_track_pass(search: _Search) -> None:
    """Busca en paralelo cada pista pendiente en Soulseek.

    Los avisos y el progreso salen de este hilo: los callbacks no ven los hilos
    de la búsqueda.
    """
    run = search.sources.soulseek_track
    state = search.states[_LABEL_SOULSEEK]

    def lookup(index: int) -> list[Match]:
        _ensure_not_cancelled(search.cancel)
        return [] if state.disabled else run(*search.infos[index])

    pool = ThreadPoolExecutor(SOULSEEK_PARALLEL)
    try:
        futures = {pool.submit(lookup, index): index for index in search.pending()}
        for future in as_completed(futures):
            try:
                found = future.result()
            except _SEARCH_ERRORS as exc:
                search.fail(_LABEL_SOULSEEK, exc)
                continue
            state.succeed()
            index = futures[future]
            search.add(index, found)
            search.notify(index)
            search.report()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def _soulseek_pass(search: _Search) -> None:
    """Soulseek: el disco entero si procede y luego pista a pista."""
    if search.sources.soulseek_album is not None and _wants_album(search):
        _soulseek_album_pass(search)
    if search.sources.soulseek_track is not None:
        _soulseek_track_pass(search)


_SOURCE_PASSES = {
    SOURCE_YTMUSIC: _ytmusic_pass,
    SOURCE_YOUTUBE: _youtube_pass,
    SOURCE_SOUNDCLOUD: _soundcloud_pass,
    SOURCE_BANDCAMP: _bandcamp_pass,
    SOURCE_SOULSEEK: _soulseek_pass,
}


def _pending_tracks(fetched: Release) -> list[tuple[int, ReleaseTrack]]:
    """Pistas sin audio propio, con su número de orden desde 1."""
    return [
        (index, track)
        for index, track in enumerate(fetched.tracks, start=1)
        if not track.stream_url
    ]


def _track_infos(
    pending: list[tuple[int, ReleaseTrack]], choice: ReleaseChoice
) -> dict[int, tuple[str, str, float]]:
    """Artista, título y duración con los que buscar cada pista pendiente."""
    return {
        index: (track.artist or choice.artist, track.title, track.duration)
        for index, track in pending
    }


def _source_states() -> dict[str, _SourceState]:
    """Un contador de fallos por etiqueta de fuente."""
    return {
        label: _SourceState()
        for label in (
            _LABEL_YTMUSIC,
            _LABEL_YOUTUBE,
            _LABEL_SOUNDCLOUD,
            _LABEL_BANDCAMP,
            _LABEL_SOULSEEK,
        )
    }


class SourceSearch:
    """Búsquedas de una fuente suelta sobre las pistas que le pida un carril.

    Conserva los contadores de fallos entre llamadas, para no volver a consultar
    una fuente que ya no responde. La búsqueda corre en el hilo que llama.
    """

    def __init__(
        self,
        fetched: Release,
        choice: ReleaseChoice,
        *,
        sources: Sources | None = None,
        on_warning: NoticeCallback | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        pending = _pending_tracks(fetched)
        self._fetched = fetched
        self._choice = choice
        self._infos = _track_infos(pending, choice)
        self._sources = sources if sources is not None else default_sources(cancel)
        self._states = _source_states()
        self._warn = on_warning if on_warning is not None else (lambda text: None)
        self._cancel = cancel

    def search(
        self,
        source: str,
        indexes: list[int],
        on_track: TrackCallback | None = None,
    ) -> dict[int, list[Match]]:
        """Busca esa fuente solo en `indexes` y devuelve sus matches por pista.

        `on_track(index, matches)` se llama en cuanto cada pista está buscada en
        esa fuente, una sola vez. Cada llamada usa su propio `_Search`: los
        carriles buscan la misma fuente en paralelo y no pueden compartir
        `matches` ni `source`.
        """
        _ensure_not_cancelled(self._cancel)
        wanted = [index for index in indexes if index in self._infos]
        if not wanted:
            return {}
        search = _Search(
            fetched=self._fetched,
            choice=self._choice,
            infos=self._infos,
            matches={index: [] for index in wanted},
            sources=self._sources,
            states=self._states,
            warn=self._warn,
            cancel=self._cancel,
            on_progress=None,
            source=source,
            on_track=on_track,
        )
        _SOURCE_PASSES[source](search)
        for index in wanted:
            search.notify(index)
        return {index: search.matches[index] for index in wanted}


def candidate_from_url(
    url: str, *, fetch_bandcamp: Callable[[str], Release] | None = None
) -> Candidate:
    """Candidato a partir de un enlace pegado por el usuario."""
    text = url.strip()
    if not (text.startswith("http://") or text.startswith("https://")):
        raise ValueError("Pega un enlace que empiece por http:// o https://.")

    if detect_service(text) == SERVICE_BANDCAMP:
        fetch = fetch_bandcamp if fetch_bandcamp is not None else bandcamp.fetch_release
        try:
            fetched = fetch(text)
        except bandcamp.BandcampError as exc:
            raise ValueError(str(exc)) from exc
        track = fetched.tracks[0] if fetched.tracks else None
        if fetched.kind != KIND_TRACK or track is None or not track.stream_url:
            raise ValueError(
                "Ese enlace de Bandcamp no es una canción con escucha abierta."
            )
        return Candidate(
            source=SOURCE_BANDCAMP,
            url=text,
            title=track.title,
            artist=fetched.artist,
            duration=track.duration,
            stream_url=track.stream_url,
        )

    return Candidate(
        source=SOURCE_MANUAL, url=text, title="", artist="", duration=0.0
    )
