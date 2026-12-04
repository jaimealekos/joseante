"""Búsqueda de canciones y álbumes en YouTube Music sin cuenta.

Usa `ytmusicapi` con un cliente compartido creado una sola vez por proceso.
Los resultados se normalizan a `trackmatch.Candidate` con la duración exacta.
"""

import locale
import re
import threading
from urllib.parse import parse_qs, urlsplit

import requests
import ytmusicapi

from .release import (
    KIND_ALBUM,
    SERVICE_YTMUSIC_ALBUM,
    Release,
    ReleaseTrack,
)
from .trackmatch import SOURCE_YTMUSIC, AlbumHit, Candidate

TIMEOUT_SECONDS = 20  # tiempo máximo de cada petición HTTP
SONG_RESULTS = 5  # canciones que se piden por búsqueda
ALBUM_RESULTS = 5  # álbumes que se piden por búsqueda
WATCH_URL = "https://music.youtube.com/watch?v={id}"
_MUSIC_HOST = "music.youtube.com"
_ALBUM_PLAYLIST_PREFIX = "OLAK5uy"
_ALBUM_BROWSE_PREFIX = "MPREb"

_YEAR_RE = re.compile(r"[0-9]{4}")
# Tipo de vídeo de las pistas de audio (frente a videoclips, con intro y final).
_AUDIO_VIDEO_TYPE = "MUSIC_VIDEO_TYPE_ATV"
# Errores que delatan un cambio de formato en las respuestas de ytmusicapi.
_ERRORS = (
    requests.RequestException,
    KeyError,
    TypeError,
    ValueError,
    IndexError,
    AttributeError,
)

_client: object | None = None
_client_lock = threading.Lock()


class YTMusicError(Exception):
    """No se pudieron obtener datos de YouTube Music."""


class _TimeoutSession(requests.Session):
    """Sesión de `requests` que pone un `timeout` por defecto a cada petición."""

    def request(self, method, url, **kwargs):
        kwargs.setdefault("timeout", TIMEOUT_SECONDS)
        return super().request(method, url, **kwargs)


def search_songs(query: str, *, client: object | None = None) -> list[Candidate]:
    """Canciones que coinciden con `query`, como `Candidate` con su duración."""
    try:
        results = _as_list(
            _client_or_default(client).search(
                query, filter="songs", limit=SONG_RESULTS
            )
        )
        candidates: list[Candidate] = []
        for item in results:
            candidate = _candidate(item)
            if candidate is None:
                continue
            candidates.append(candidate)
            if len(candidates) == SONG_RESULTS:
                break
        return candidates
    except _ERRORS as exc:
        raise YTMusicError(_message(exc)) from exc


def search_albums(query: str, *, client: object | None = None) -> list[AlbumHit]:
    """Álbumes que coinciden con `query`, para el diálogo de confirmación."""
    try:
        results = _as_list(
            _client_or_default(client).search(
                query, filter="albums", limit=ALBUM_RESULTS
            )
        )
        hits: list[AlbumHit] = []
        for item in results:
            hit = _album_hit(item)
            if hit is None:
                continue
            hits.append(hit)
            if len(hits) == ALBUM_RESULTS:
                break
        return hits
    except _ERRORS as exc:
        raise YTMusicError(_message(exc)) from exc


def album_tracks(browse_id: str, *, client: object | None = None) -> list[Candidate]:
    """Pistas del álbum `browse_id`, en su orden, como `Candidate`.

    Si el álbum trae lista de audio propia, se prefieren sus pistas; si esa
    lista falla o viene vacía, se usan las del álbum. Se saltan los videoclips.
    """
    try:
        client_obj = _client_or_default(client)
        data = client_obj.get_album(browse_id)
        if not isinstance(data, dict):
            raise TypeError(f"respuesta de tipo {type(data).__name__}")
        tracks = data.get("tracks")
        if not isinstance(tracks, list):
            raise TypeError("respuesta sin lista de pistas")
        playlist_id = data.get("audioPlaylistId")
        if isinstance(playlist_id, str) and playlist_id:
            audio = _playlist_tracks(client_obj, playlist_id)
            if audio is not None:
                tracks = audio
        fallback = _artist_names(data)
        candidates: list[Candidate] = []
        for track in tracks:
            candidate = _candidate(track, fallback_artist=fallback)
            if candidate is not None:
                candidates.append(candidate)
        return candidates
    except _ERRORS as exc:
        raise YTMusicError(_message(exc)) from exc


def fetch_album(url: str, *, client: object | None = None) -> Release:
    """Lee un álbum de YouTube Music a partir de su enlace y lo normaliza.

    Acepta el enlace de una lista de álbum (``OLAK5uy…``), que se traduce a su
    ``browseId``, o el de la ficha (``MPREb…``), que ya lo lleva. Las pistas sin
    ``videoId`` se conservan sin ``source_url`` para que las resuelva el buscador.
    """
    try:
        client_obj = _client_or_default(client)
        browse_id = _album_browse_id(url, client_obj)
        data = client_obj.get_album(browse_id)
        return _release_from_album(data, url)
    except _ERRORS as exc:
        raise YTMusicError(_message(exc)) from exc


def _album_browse_id(url: str, client: object) -> str:
    """``browseId`` del álbum del enlace; error si el enlace no es de un álbum."""
    try:
        parts = urlsplit(url.strip())
    except ValueError as exc:
        raise YTMusicError(f"El enlace no es de un álbum de YouTube Music: {url}") from exc
    if parts.hostname != _MUSIC_HOST:
        raise YTMusicError(f"El enlace no es de un álbum de YouTube Music: {url}")

    values = parse_qs(parts.query).get("list", [])
    if parts.path.rstrip("/") == "/playlist" and values:
        if not values[0].startswith(_ALBUM_PLAYLIST_PREFIX):
            raise YTMusicError(f"El enlace no es de un álbum de YouTube Music: {url}")
        browse_id = client.get_album_browse_id(values[0])
        if not isinstance(browse_id, str) or not browse_id:
            raise YTMusicError("YouTube Music no devolvió el álbum de esa lista.")
        return browse_id

    prefix = "/browse/"
    if parts.path.startswith(prefix):
        browse_id = parts.path[len(prefix) :].strip("/")
        if browse_id.startswith(_ALBUM_BROWSE_PREFIX):
            return browse_id
    raise YTMusicError(f"El enlace no es de un álbum de YouTube Music: {url}")


def _release_from_album(data: object, url: str) -> Release:
    """`Release` de la respuesta de `get_album`."""
    if not isinstance(data, dict):
        raise TypeError(f"respuesta de tipo {type(data).__name__}")
    tracks = data.get("tracks")
    if not isinstance(tracks, list):
        raise TypeError("respuesta sin lista de pistas")
    artist = _artist_names(data)
    return Release(
        service=SERVICE_YTMUSIC_ALBUM,
        kind=KIND_ALBUM,
        url=url,
        title=str(data.get("title") or ""),
        artist=artist,
        year=_year(data.get("year")),
        cover_url=_largest_thumbnail(data.get("thumbnails")),
        tracks=tuple(
            _release_track(item, position, artist)
            for position, item in enumerate(tracks, start=1)
            if isinstance(item, dict)
        ),
    )


def _release_track(item: dict, position: int, fallback_artist: str) -> ReleaseTrack:
    """Pista del álbum con enlace propio si tiene ``videoId``."""
    video_id = item.get("videoId")
    source_url = (
        WATCH_URL.format(id=video_id)
        if isinstance(video_id, str) and video_id
        else ""
    )
    return ReleaseTrack(
        title=str(item.get("title") or ""),
        artist=_artist_names(item) or fallback_artist,
        number=position,
        duration=_duration(item.get("duration_seconds")),
        source_url=source_url,
        source=SOURCE_YTMUSIC if source_url else "",
    )


def _largest_thumbnail(thumbnails: object) -> str:
    """URL de la miniatura de mayor tamaño; `""` si no hay ninguna válida."""
    if not isinstance(thumbnails, list):
        return ""
    valid = [
        item
        for item in thumbnails
        if isinstance(item, dict) and isinstance(item.get("url"), str) and item["url"]
    ]
    if not valid:
        return ""

    def area(item: dict) -> int:
        width = item.get("width")
        height = item.get("height")
        return (
            (width if isinstance(width, int) and not isinstance(width, bool) else 0)
            * (height if isinstance(height, int) and not isinstance(height, bool) else 0)
        )

    return max(valid, key=area)["url"]


def _make_client() -> object:
    """Cliente de `ytmusicapi` con `timeout`; restaura el locale del proceso."""
    saved = locale.setlocale(locale.LC_ALL)
    try:
        return ytmusicapi.YTMusic(requests_session=_TimeoutSession())
    finally:
        locale.setlocale(locale.LC_ALL, saved)


def _client_or_default(client: object | None) -> object:
    """Cliente inyectado o el compartido, creado de forma perezosa."""
    return client if client is not None else _shared_client()


def _shared_client() -> object:
    """Cliente de módulo, creado una sola vez bajo cerrojo."""
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = _make_client()
    return _client


def _candidate(item: object, *, fallback_artist: str = "") -> Candidate | None:
    """`Candidate` de un resultado o pista; `None` si no vale.

    Se descarta si no trae `videoId` válido o si su `videoType` es un
    videoclip (lo encontrará la búsqueda de canciones).
    """
    if not isinstance(item, dict):
        return None
    video_type = item.get("videoType")
    if video_type is not None and video_type != _AUDIO_VIDEO_TYPE:
        return None
    video_id = item.get("videoId")
    if not isinstance(video_id, str) or not video_id:
        return None
    return Candidate(
        source=SOURCE_YTMUSIC,
        url=WATCH_URL.format(id=video_id),
        title=str(item.get("title") or ""),
        artist=_artist_names(item) or fallback_artist,
        duration=_duration(item.get("duration_seconds")),
    )


def _playlist_tracks(client: object, playlist_id: str) -> list | None:
    """Pistas de la lista de audio; `None` si la llamada falla o viene vacía.

    Si `get_playlist` falla se descarta a propósito: el contrato manda caer a
    las pistas de `get_album`.
    """
    try:
        data = client.get_playlist(playlist_id, limit=None)
    except _ERRORS:
        return None
    if not isinstance(data, dict):
        return None
    tracks = data.get("tracks")
    if not isinstance(tracks, list) or not tracks:
        return None
    return tracks


def _album_hit(item: object) -> AlbumHit | None:
    """`AlbumHit` de un resultado de búsqueda; `None` si no trae `browseId`."""
    if not isinstance(item, dict):
        return None
    browse_id = item.get("browseId")
    if not isinstance(browse_id, str) or not browse_id:
        return None
    return AlbumHit(
        browse_id=browse_id,
        title=str(item.get("title") or ""),
        artist=_artist_names(item),
        year=_year(item.get("year")),
    )


def _artist_names(item: dict) -> str:
    """Nombres de ``item["artists"]`` unidos con `", "`."""
    artists = item.get("artists")
    if not isinstance(artists, list):
        return ""
    names = [
        artist["name"]
        for artist in artists
        if isinstance(artist, dict)
        and isinstance(artist.get("name"), str)
        and artist["name"]
    ]
    return ", ".join(names)


def _duration(value: object) -> float:
    """Segundos de una duración numérica positiva; `0.0` en cualquier otro caso."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return 0.0


def _year(value: object) -> str:
    """Año de exactamente cuatro cifras; `""` si falta o no vale."""
    if isinstance(value, bool):
        return ""
    text = str(value)
    return text if _YEAR_RE.fullmatch(text) else ""


def _as_list(value: object) -> list:
    """Devuelve `value` si es una lista; si no, lanza `TypeError`."""
    if not isinstance(value, list):
        raise TypeError(f"respuesta de tipo {type(value).__name__}")
    return value


def _message(exc: Exception) -> str:
    """Mensaje de error común ante un formato inesperado."""
    return f"YouTube Music no respondió como se esperaba: {exc}"
