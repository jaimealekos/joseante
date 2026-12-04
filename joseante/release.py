"""Tipos y utilidades de un lanzamiento musical (Spotify o Bandcamp).

Funciones puras, sin E/S: detección del servicio de una URL, artistas
candidatos para el diálogo de confirmación y traducción de una pista a las
etiquetas ID3 con los datos confirmados por el usuario.
"""

from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from .album import TrackTags, UNKNOWN_ARTIST, UNKNOWN_TITLE

SERVICE_YOUTUBE = "youtube"
SERVICE_SPOTIFY = "spotify"
SERVICE_BANDCAMP = "bandcamp"
SERVICE_SOUNDCLOUD = "soundcloud"
SERVICE_YTMUSIC_ALBUM = "ytmusic"

KIND_ALBUM = "album"
KIND_TRACK = "track"
KIND_PLAYLIST = "playlist"

VARIOUS_ARTISTS = "Various Artists"

_SPOTIFY_HOSTS = ("open.spotify.com", "play.spotify.com")
_SPOTIFY_SCHEME = "spotify:"
_BANDCAMP_HOST = "bandcamp.com"
_SOUNDCLOUD_HOSTS = ("soundcloud.com", "m.soundcloud.com", "on.soundcloud.com")
_YTMUSIC_HOST = "music.youtube.com"
_YTMUSIC_ALBUM_PLAYLIST = "OLAK5uy"
_YTMUSIC_ALBUM_BROWSE = "/browse/MPREb"
_WWW_PREFIX = "www."


@dataclass(frozen=True)
class ReleaseTrack:
    """Pista de un lanzamiento; los campos desconocidos llevan el valor por defecto."""

    title: str
    artist: str
    number: int
    duration: float
    stream_url: str = ""
    preview_url: str = ""
    source_url: str = ""  # enlace propio de la pista (SoundCloud, YouTube Music)
    source: str = ""      # "soundcloud" o "ytmusic"; vacío en Bandcamp y Spotify


@dataclass(frozen=True)
class Release:
    """Lanzamiento musical normalizado a partir de un servicio externo."""

    service: str
    kind: str
    url: str
    title: str
    artist: str
    year: str
    cover_url: str
    tracks: tuple[ReleaseTrack, ...]
    declared_total: int = 0  # total anunciado; 0 si no se conoce o coincide


@dataclass(frozen=True)
class ReleaseChoice:
    """Artista, álbum y año confirmados por el usuario."""

    artist: str
    album: str
    year: str


@dataclass
class _Candidate:
    """Grupo de artistas iguales según ``casefold`` y sus pistas."""

    name: str
    tracks: int = 0


def detect_service(url: str) -> str:
    """Servicio de `url`; cualquier caso no reconocido se trata como YouTube.

    El host no distingue mayúsculas ni el prefijo ``www.``. Un esquema
    ``spotify:`` también identifica a Spotify.
    """
    text = url.strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        return SERVICE_YOUTUBE
    host = parts.hostname or ""
    if host.startswith(_WWW_PREFIX):
        host = host[len(_WWW_PREFIX) :]

    if host in _SPOTIFY_HOSTS or text.lower().startswith(_SPOTIFY_SCHEME):
        return SERVICE_SPOTIFY
    if host == _BANDCAMP_HOST or host.endswith("." + _BANDCAMP_HOST):
        return SERVICE_BANDCAMP
    if host in _SOUNDCLOUD_HOSTS:
        return SERVICE_SOUNDCLOUD
    if host == _YTMUSIC_HOST and _is_ytmusic_album(parts):
        return SERVICE_YTMUSIC_ALBUM
    return SERVICE_YOUTUBE


def _is_ytmusic_album(parts) -> bool:
    """¿La URL de YouTube Music es un álbum? Solo ``OLAK5uy`` y ``MPREb``."""
    if parts.path.startswith(_YTMUSIC_ALBUM_BROWSE):
        return True
    if parts.path.rstrip("/") != "/playlist":
        return False
    values = parse_qs(parts.query).get("list", [])
    return bool(values) and values[0].startswith(_YTMUSIC_ALBUM_PLAYLIST)


def is_music_service(service: str) -> bool:
    """¿El servicio es una fuente de música? YouTube representa cualquier web."""
    return service != SERVICE_YOUTUBE


def artist_candidates(release: Release) -> list[tuple[str, int]]:
    """Artistas distintos del lanzamiento para el diálogo de confirmación.

    Agrupa por ``strip().casefold()`` descartando los vacíos. Cada grupo da
    ``(nombre, n)``: la grafía de la primera aparición y el número de pistas
    del grupo (``release.artist`` no suma pistas). El grupo de
    ``release.artist`` va primero; el resto, por ``n`` descendente y, a
    igualdad, por orden de aparición. Lista vacía si no hay ninguno.
    """
    groups: dict[str, _Candidate] = {}
    order: list[str] = []

    def register(name: str, is_track: bool) -> None:
        key = name.casefold()
        candidate = groups.get(key)
        if candidate is not None:
            if is_track:
                candidate.tracks += 1
            return
        groups[key] = _Candidate(name, 1 if is_track else 0)
        order.append(key)

    main_name = release.artist.strip()
    main_key = main_name.casefold() if main_name else ""
    if main_name:
        register(main_name, False)
    for track in release.tracks:
        name = track.artist.strip()
        if name:
            register(name, True)

    items = [(key, groups[key]) for key in order]
    first = [item for item in items if item[0] == main_key] if main_key else []
    rest = [item for item in items if not (main_key and item[0] == main_key)]
    rest.sort(key=lambda item: item[1].tracks, reverse=True)
    return [(candidate.name, candidate.tracks) for _, candidate in first + rest]


def default_choice(release: Release) -> ReleaseChoice:
    """Elección inicial: primer artista candidato (o ``UNKNOWN_ARTIST``)."""
    candidates = artist_candidates(release)
    artist = candidates[0][0] if candidates else UNKNOWN_ARTIST
    return ReleaseChoice(
        artist=artist,
        album=release.title.strip(),
        year=release.year.strip(),
    )


def default_playlist_choice(release: Release, current_year: str) -> ReleaseChoice:
    """Elección inicial de una playlist: varios artistas y el año en curso."""
    return ReleaseChoice(
        artist=VARIOUS_ARTISTS,
        album=release.title.strip(),
        year=current_year,
    )


def track_tags(
    release: Release, track: ReleaseTrack, choice: ReleaseChoice
) -> TrackTags:
    """Etiquetas ID3 de `track` con el artista común confirmado por el usuario.

    En un álbum se numeran las pistas con el total; en una canción suelta el
    número y el total quedan a 0. En una playlist cada pista conserva su
    artista y el confirmado por el usuario pasa a ser el artista del álbum.
    """
    if release.kind == KIND_PLAYLIST:
        return TrackTags(
            artist=track.artist.strip() or UNKNOWN_ARTIST,
            title=track.title.strip() or UNKNOWN_TITLE,
            album=choice.album.strip(),
            year=choice.year.strip(),
            track=track.number,
            total=len(release.tracks),
            album_artist=choice.artist.strip(),
        )

    if release.kind == KIND_ALBUM:
        number = track.number
        total = len(release.tracks)
    else:
        number = 0
        total = 0

    return TrackTags(
        artist=choice.artist.strip(),
        title=track.title.strip() or UNKNOWN_TITLE,
        album=choice.album.strip(),
        year=choice.year.strip(),
        track=number,
        total=total,
    )
