"""Metadatos de Spotify sin cuenta, leyendo el JSON público de la página embed."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Callable
from urllib.parse import urlsplit

from . import web
from .release import (
    KIND_ALBUM,
    KIND_PLAYLIST,
    KIND_TRACK,
    SERVICE_SPOTIFY,
    Release,
    ReleaseTrack,
)

EMBED_URL = "https://open.spotify.com/embed/{kind}/{id}"
# Tamaño de portada preferido, solo informativo: la elegida es la de mayor ancho.
COVER_PREFERRED_SIZE = 640
# El embed de una playlist trae como mucho estas pistas; el resto, por la API.
EMBED_PAGE = 100
PLAYLIST_PAGE = 100
FETCH_WORKERS = 8
PLAYLIST_API_URL = (
    "https://spclient.wg.spotify.com/playlist/v2/playlist/{id}"
    "?from={offset}&length={length}"
)

_ID_LENGTH = 22
_YEAR_DIGITS = 4
_MS_PER_SECOND = 1000

_SPOTIFY_HOSTS = ("open.spotify.com", "play.spotify.com")
_SPOTIFY_SCHEME = "spotify:"
_KINDS = (KIND_ALBUM, KIND_TRACK, KIND_PLAYLIST)
_USER_SEGMENT = "user"
_TRACK_URI_PREFIX = "spotify:track:"
_ID_RE = re.compile(rf"[0-9A-Za-z]{{{_ID_LENGTH}}}")
_YEAR_RE = re.compile(rf"[0-9]{{{_YEAR_DIGITS}}}")
_SCRIPT_RE = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S
)
_NBSP = "\xa0"

_MESSAGE_BAD_DATA = (
    "Spotify no devolvió los datos esperados; puede que haya cambiado su página. "
    "Prueba más tarde o actualiza joseante."
)
_MESSAGE_NO_TRACKS = "El álbum de Spotify no tiene pistas disponibles."
_MESSAGE_PLAYLIST_NO_TRACKS = "La playlist de Spotify no tiene pistas disponibles."
# Texto fijo: el detalle del fallo podría arrastrar el token anónimo.
_MESSAGE_PLAYLIST_PARTIAL = (
    "No se pudo leer la lista completa de la playlist de Spotify: "
    "se sigue con las pistas conseguidas."
)


class SpotifyError(Exception):
    """No se pudieron obtener los metadatos de Spotify."""


def parse_spotify_url(url: str) -> tuple[str, str]:
    """Devuelve ``(tipo, id)`` de un enlace o URI de Spotify.

    Acepta enlaces web (`open.spotify.com` o `play.spotify.com`) con prefijo
    de idioma o `embed`, rutas `/user/<nombre>/playlist/<id>` y URIs
    `spotify:album:<id>`, `spotify:track:<id>` y `spotify:playlist:<id>`.
    """
    text = url.strip()
    if text.lower().startswith(_SPOTIFY_SCHEME):
        parts = text.split(":")
        if len(parts) >= 3:
            return _checked_kind(parts[1].lower(), parts[2], url)
        raise SpotifyError(_message_unrecognized(url))

    host = urlsplit(text).hostname or ""
    if host not in _SPOTIFY_HOSTS:
        raise SpotifyError(_message_unrecognized(url))

    segments = [segment for segment in urlsplit(text).path.split("/") if segment]
    while segments and (segments[0] == "embed" or segments[0].startswith("intl-")):
        segments.pop(0)
    if segments and segments[0] == _USER_SEGMENT:
        segments = segments[2:]
    if len(segments) < 2:
        raise SpotifyError(_message_unrecognized(url))
    return _checked_kind(segments[0].lower(), segments[1], url)


def parse_embed_entity(html: str) -> dict:
    """Extrae el `entity` del `<script id="__NEXT_DATA__">` de la página embed."""
    try:
        entity = _embed_state(html)["data"]["entity"]
    except (KeyError, TypeError) as exc:
        raise SpotifyError(_MESSAGE_BAD_DATA) from exc
    if not isinstance(entity, dict):
        raise SpotifyError(_MESSAGE_BAD_DATA)
    return entity


def release_from_entities(
    url: str, entity: dict, first_track: dict | None
) -> Release:
    """Normaliza el `entity` de Spotify a un `Release`."""
    kind = entity.get("type")
    if kind == KIND_ALBUM:
        return _release_album(url, entity, first_track)
    if kind == KIND_TRACK:
        return _release_track(url, entity, first_track)
    if kind == KIND_PLAYLIST:
        return _release_playlist(url, entity)
    raise SpotifyError(_message_wrong_kind(kind))


def fetch_release(
    url: str,
    *,
    fetch_text: Callable[[str], str] | None = None,
    fetch_json: Callable[[str, dict[str, str]], dict] | None = None,
    on_notice: Callable[[str], None] | None = None,
) -> Release:
    """Descarga y normaliza el lanzamiento de Spotify de `url`.

    En una playlist larga, un fallo al pedir las pistas que no trae el embed no
    es error: se avisa por `on_notice` y se sigue con las conseguidas.
    """
    fetch = fetch_text if fetch_text is not None else web.fetch_text
    kind, identifier = parse_spotify_url(url)
    try:
        html = fetch(EMBED_URL.format(kind=kind, id=identifier))
    except web.WebError as exc:
        raise SpotifyError(str(exc)) from exc
    entity = parse_embed_entity(html)

    first_track = None
    if kind == KIND_ALBUM and not _year_from(entity):
        first_track = _fetch_first_track(entity, fetch)
    release = release_from_entities(url, entity, first_track)
    if release.kind != KIND_PLAYLIST:
        return release
    embed_count = len(entity["trackList"])
    if embed_count < EMBED_PAGE:
        return release
    uris, total = _remaining_track_uris(
        identifier,
        _access_token(html),
        embed_count,
        fetch_json if fetch_json is not None else _fetch_json,
        on_notice,
    )
    return _with_extra_tracks(release, uris, total, fetch)


def _embed_state(html: str) -> dict:
    """`props.pageProps.state` del `__NEXT_DATA__` de la página embed."""
    match = _SCRIPT_RE.search(html)
    if match is None:
        raise SpotifyError(_MESSAGE_BAD_DATA)
    try:
        return json.loads(match.group(1))["props"]["pageProps"]["state"]
    except (ValueError, KeyError, TypeError) as exc:
        raise SpotifyError(_MESSAGE_BAD_DATA) from exc


def _access_token(html: str) -> str:
    """Token anónimo de la página embed; `""` si no está."""
    try:
        token = _embed_state(html)["settings"]["session"]["accessToken"]
    except (SpotifyError, KeyError, TypeError):
        return ""
    return _text(token)


def _fetch_json(url: str, headers: dict[str, str]) -> dict:
    """GET por defecto de la API de playlists."""
    return json.loads(web.fetch_text(url, headers=headers))


def _remaining_track_uris(
    identifier: str,
    token: str,
    start: int,
    fetch_json: Callable[[str, dict[str, str]], dict],
    on_notice: Callable[[str], None] | None,
) -> tuple[list[str], int]:
    """Uris de las pistas desde la posición `start` y total anunciado (0 si no).

    Ante un fallo avisa y devuelve lo conseguido hasta ese momento.
    """
    uris: list[str] = []
    total = 0
    offset = start
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    try:
        while token:
            page_url = PLAYLIST_API_URL.format(
                id=identifier, offset=offset, length=PLAYLIST_PAGE
            )
            total, items = _parse_playlist_page(fetch_json(page_url, headers))
            uris += [uri for uri in items if uri.startswith(_TRACK_URI_PREFIX)]
            offset += len(items)
            if not items or offset >= total:
                return uris, total
    except (web.WebError, ValueError, KeyError, TypeError):
        pass
    if on_notice is not None:
        on_notice(_MESSAGE_PLAYLIST_PARTIAL)
    return uris, total


def _parse_playlist_page(page: dict) -> tuple[int, list[str]]:
    """Total y uris de una respuesta de la API; `ValueError` si no es válida."""
    total = page["length"]
    items = page["contents"]["items"]
    if not isinstance(total, int) or isinstance(total, bool):
        raise ValueError("«length» no es un entero")
    if not isinstance(items, list):
        raise ValueError("«contents.items» no es una lista")
    return total, [_text(item["uri"]) for item in items]


def _with_extra_tracks(
    release: Release, uris: list[str], total: int, fetch: Callable[[str], str]
) -> Release:
    """Añade las pistas de `uris` en orden, saltando las que fallan."""
    tracks = list(release.tracks)
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as executor:
        for track in executor.map(lambda uri: _fetch_track(uri, fetch), uris):
            if track is not None:
                tracks.append(replace(track, number=len(tracks) + 1))
    return replace(
        release,
        tracks=tuple(tracks),
        declared_total=total if total != len(tracks) else 0,
    )


def _fetch_track(uri: str, fetch: Callable[[str], str]) -> ReleaseTrack | None:
    """Pista de un uri desde su embed; `None` si falla o no tiene título."""
    identifier = uri[len(_TRACK_URI_PREFIX) :]
    try:
        html = fetch(EMBED_URL.format(kind=KIND_TRACK, id=identifier))
        release = _release_track(uri, parse_embed_entity(html), None)
    except (web.WebError, SpotifyError):
        return None
    track = release.tracks[0]
    return track if track.title else None


def _release_album(url: str, entity: dict, first_track: dict | None) -> Release:
    """`Release` de un álbum; exige al menos una pista."""
    track_list = entity.get("trackList")
    if not isinstance(track_list, list) or not track_list:
        raise SpotifyError(_MESSAGE_NO_TRACKS)

    year = _year_from(entity) or _year_from(first_track)
    tracks = tuple(
        ReleaseTrack(
            title=_normalize(_text(item.get("title"))),
            artist=_normalize(_text(item.get("subtitle"))),
            number=index,
            duration=_duration(item.get("duration")),
            preview_url=_preview_url(item),
        )
        for index, item in enumerate(_dicts(track_list), start=1)
    )
    return Release(
        service=SERVICE_SPOTIFY,
        kind=KIND_ALBUM,
        url=url,
        title=_entity_title(entity),
        artist=_normalize(_text(entity.get("subtitle"))),
        year=year,
        cover_url=_cover_url(entity),
        tracks=tracks,
    )


def _release_track(url: str, entity: dict, first_track: dict | None) -> Release:
    """`Release` de una canción suelta (una sola pista, sin número de álbum)."""
    artist = _artist_names(entity)
    title = _entity_title(entity)
    track = ReleaseTrack(
        title=title,
        artist=artist,
        number=1,
        duration=_duration(entity.get("duration")),
        preview_url=_preview_url(entity),
    )
    return Release(
        service=SERVICE_SPOTIFY,
        kind=KIND_TRACK,
        url=url,
        title="",
        artist=artist,
        year=_year_from(entity) or _year_from(first_track),
        cover_url=_cover_url(entity),
        tracks=(track,),
    )


def _release_playlist(url: str, entity: dict) -> Release:
    """`Release` de una playlist con las pistas del embed; exige alguna."""
    track_list = entity.get("trackList")
    if not isinstance(track_list, list) or not track_list:
        raise SpotifyError(_MESSAGE_PLAYLIST_NO_TRACKS)

    items = [
        item for item in _dicts(track_list) if _normalize(_text(item.get("title")))
    ]
    tracks = tuple(
        ReleaseTrack(
            title=_normalize(_text(item.get("title"))),
            artist=_normalize(_text(item.get("subtitle"))),
            number=index,
            duration=_duration(item.get("duration")),
            preview_url=_preview_url(item),
        )
        for index, item in enumerate(items, start=1)
    )
    return Release(
        service=SERVICE_SPOTIFY,
        kind=KIND_PLAYLIST,
        url=url,
        title=_entity_title(entity),
        artist="",
        year="",
        cover_url=_cover_url(entity) or _cover_art_url(entity),
        tracks=tracks,
    )


def _fetch_first_track(entity: dict, fetch: Callable[[str], str]) -> dict | None:
    """`entity` de la primera pista del álbum, o `None` si no se puede obtener."""
    identifier = _first_track_id(entity)
    if not identifier:
        return None
    try:
        html = fetch(EMBED_URL.format(kind=KIND_TRACK, id=identifier))
        return parse_embed_entity(html)
    except (web.WebError, SpotifyError):
        return None


def _first_track_id(entity: dict) -> str:
    """Id de la primera pista desde ``trackList[0]["uri"]``; `""` si no hay."""
    track_list = entity.get("trackList")
    if not isinstance(track_list, list) or not track_list:
        return ""
    first = track_list[0]
    if not isinstance(first, dict):
        return ""
    uri = first.get("uri")
    if isinstance(uri, str) and ":" in uri:
        return uri.rsplit(":", 1)[-1]
    return ""


def _checked_kind(kind: str, identifier: str, url: str) -> tuple[str, str]:
    """Valida tipo e id, o lanza el `SpotifyError` que corresponde."""
    if kind not in _KINDS:
        raise SpotifyError(_message_wrong_kind(kind))
    if not _ID_RE.fullmatch(identifier):
        raise SpotifyError(_message_unrecognized(url))
    return kind, identifier


def _entity_title(entity: dict) -> str:
    """Nombre del `entity`, con `title` como alternativa."""
    title = _normalize(_text(entity.get("name")))
    if title:
        return title
    return _normalize(_text(entity.get("title")))


def _artist_names(entity: dict) -> str:
    """Nombres de ``entity["artists"]`` unidos con `", "`."""
    artists = entity.get("artists")
    if not isinstance(artists, list):
        return ""
    names = [
        _text(artist.get("name")).strip()
        for artist in artists
        if isinstance(artist, dict) and _text(artist.get("name")).strip()
    ]
    return _normalize(", ".join(names))


def _cover_url(entity: dict) -> str:
    """URL de la portada de mayor ``maxWidth``; `""` si no hay."""
    visual = entity.get("visualIdentity")
    if not isinstance(visual, dict):
        return ""
    images = visual.get("image")
    if not isinstance(images, list):
        return ""

    best_url = ""
    best_width = -1.0
    chosen = False
    for image in images:
        if not isinstance(image, dict):
            continue
        width = image.get("maxWidth")
        if not isinstance(width, (int, float)) or isinstance(width, bool):
            width = -1.0
        if not chosen or width > best_width:
            chosen = True
            best_width = width
            url = image.get("url")
            best_url = url if isinstance(url, str) else ""
    return best_url


def _cover_art_url(entity: dict) -> str:
    """URL de ``coverArt.sources[0]``; `""` si no hay."""
    cover_art = entity.get("coverArt")
    sources = cover_art.get("sources") if isinstance(cover_art, dict) else None
    if not isinstance(sources, list) or not sources:
        return ""
    first = sources[0]
    return _text(first.get("url")) if isinstance(first, dict) else ""


def _year_from(entity: dict | None) -> str:
    """Año de 4 cifras de ``releaseDate.isoString``; `""` si falta o no vale."""
    if not isinstance(entity, dict):
        return ""
    release_date = entity.get("releaseDate")
    if not isinstance(release_date, dict):
        return ""
    iso = release_date.get("isoString")
    if isinstance(iso, str) and _YEAR_RE.fullmatch(iso[:_YEAR_DIGITS]):
        return iso[:_YEAR_DIGITS]
    return ""


def _duration(milliseconds: object) -> float:
    """Milisegundos a segundos; `0.0` si falta o no es número."""
    if isinstance(milliseconds, (int, float)) and not isinstance(milliseconds, bool):
        return milliseconds / _MS_PER_SECOND
    return 0.0


def _preview_url(item: dict) -> str:
    """Muestra MP3 de ``audioPreview``; `""` si falta o no es una URL HTTPS."""
    preview = item.get("audioPreview")
    if not isinstance(preview, dict):
        return ""
    url = preview.get("url")
    if isinstance(url, str) and url.startswith("https://"):
        return url
    return ""


def _dicts(values: list) -> list[dict]:
    """Convierte cada elemento en dict; los que no lo son quedan vacíos."""
    return [value if isinstance(value, dict) else {} for value in values]


def _text(value: object) -> str:
    """Devuelve `value` si es `str`; en cualquier otro caso, cadena vacía."""
    return value if isinstance(value, str) else ""


def _normalize(text: str) -> str:
    """Cambia el espacio duro por uno normal y recorta los extremos."""
    return text.replace(_NBSP, " ").strip()


def _message_wrong_kind(kind: object) -> str:
    """Mensaje para un tipo de enlace no admitido."""
    return (
        "Solo se pueden descargar canciones, álbumes y playlists de Spotify "
        f"(el enlace es de tipo {kind})."
    )


def _message_unrecognized(url: str) -> str:
    """Mensaje para una URL que no apunta a canción, álbum ni playlist."""
    return f"El enlace no es de una canción, un álbum ni una playlist de Spotify: {url}"
