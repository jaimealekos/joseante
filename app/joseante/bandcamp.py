"""Metadatos y pistas de un álbum o canción de Bandcamp.

La página pública de Bandcamp lleva en un atributo `data-tralbum` el JSON del
lanzamiento y, en las canciones, otro `data-embed`. De ahí se sacan el artista,
el título, el año, la portada y los enlaces MP3 de escucha abierta (128 kbps),
que se devuelven como `release.Release`. Además, `search_tracks` consulta el
autocompletado público y devuelve las pistas con audio abierto que encuentra.
"""

import html as _html
import json
import re
from typing import Callable
from urllib.parse import urlsplit

from . import web
from .release import (
    KIND_ALBUM,
    KIND_TRACK,
    SERVICE_BANDCAMP,
    Release,
    ReleaseTrack,
    detect_service,
)
from .trackmatch import Candidate, SOURCE_BANDCAMP

COVER_URL = "https://f4.bcbits.com/img/a{art_id}_10.jpg"  # tamaño original (_10)
STREAM_FORMAT = "mp3-128"
SEARCH_API = "https://bandcamp.com/api/bcsearch_public_api/1/autocomplete_elastic"
SEARCH_LIMIT = 3  # resultados de pista cuya página se consulta
_SEARCH_FORMAT_MESSAGE = "La búsqueda de Bandcamp devolvió un formato inesperado."

_NO_DATA_MESSAGE = (
    "Bandcamp no devolvió los datos esperados; comprueba que el enlace es de "
    "un álbum o una canción."
)
_UNSUPPORTED_TYPE_MESSAGE = "Solo se pueden descargar canciones y álbumes de Bandcamp."
_EMPTY_RELEASE_MESSAGE = "El lanzamiento de Bandcamp no tiene pistas."
_ANTIBOT_MESSAGE = (
    "Bandcamp ha pedido una verificación antibot; abre el enlace en el navegador "
    "y vuelve a intentarlo."
)
_ANTIBOT_MARKER = "Client Challenge"

_TRALBUM_RE = re.compile(r'data-tralbum="([^"]*)"')
_EMBED_RE = re.compile(r'data-embed="([^"]*)"')
_YEAR_RE = re.compile(r"\b(\d{4})\b")
_OG_IMAGE_RE = re.compile(r'<meta[^>]*property=["\']og:image["\'][^>]*>', re.IGNORECASE)
_CONTENT_RE = re.compile(r'content=["\']([^"\']*)["\']', re.IGNORECASE)


class BandcampError(Exception):
    """No se pudo interpretar el lanzamiento de Bandcamp."""


def _text(value: object) -> str:
    """Devuelve `value` si es `str`; en cualquier otro caso, cadena vacía."""
    return value if isinstance(value, str) else ""


def _json_attr(pattern: re.Pattern, page: str) -> object:
    """JSON del atributo que captura `pattern`; `None` si falta o no es válido."""
    match = pattern.search(page)
    if match is None:
        return None
    try:
        return json.loads(_html.unescape(match.group(1)))
    except ValueError:
        return None


def _int_or_none(value: object) -> int | None:
    """`value` si es entero (no `bool`); `None` en cualquier otro caso."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _year_from(tralbum: dict) -> str:
    """Año (4 cifras) de la primera fecha presente: `album_release_date` o, si es
    nula, `current.release_date`. Sin fecha o sin 4 cifras, `""`."""
    current = tralbum.get("current")
    current = current if isinstance(current, dict) else {}
    value = tralbum.get("album_release_date")
    if value is None:
        value = current.get("release_date")
    if not isinstance(value, str):
        return ""
    match = _YEAR_RE.search(value)
    return match.group(1) if match is not None else ""


def _cover_from(page: str, tralbum: dict) -> str:
    """Portada desde `art_id` o, si no, desde el `og:image`; si no, `""`."""
    art_id = _int_or_none(tralbum.get("art_id"))
    if art_id is not None:
        return COVER_URL.format(art_id=art_id)
    match = _OG_IMAGE_RE.search(page)
    if match is not None:
        content = _CONTENT_RE.search(match.group(0))
        if content is not None:
            return _html.unescape(content.group(1)).strip()
    return ""


def _duration(value: object) -> float:
    """`float(value)`; `0.0` si falta o está vacío; `BandcampError` si no es número."""
    if value is None or value == "":
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise BandcampError(
            f"Duración de pista no válida en Bandcamp: {value!r}."
        ) from exc


def _track_from(data: object, position: int, kind: str) -> ReleaseTrack:
    """Pista desde un elemento de `trackinfo` (posición 1..n si falta `track_num`)."""
    info = data if isinstance(data, dict) else {}
    number = _int_or_none(info.get("track_num"))
    if number is None or number < 1:
        number = position
    if kind == KIND_TRACK:
        number = 1

    file_data = info.get("file")
    stream_url = ""
    if isinstance(file_data, dict):
        stream_url = _text(file_data.get(STREAM_FORMAT)).strip()

    return ReleaseTrack(
        title=_text(info.get("title")).strip(),
        artist=_text(info.get("artist")).strip(),
        number=number,
        duration=_duration(info.get("duration")),
        stream_url=stream_url,
        preview_url=stream_url,
    )


def _title_from(kind: str, tralbum: dict, embed: dict) -> str:
    """Título del lanzamiento: álbum de `current`, canción de `album_embed_data`."""
    if kind == KIND_ALBUM:
        current = tralbum.get("current")
        current = current if isinstance(current, dict) else {}
        return _text(current.get("title")).strip()
    album_embed = embed.get("album_embed_data")
    album_embed = album_embed if isinstance(album_embed, dict) else {}
    return _text(album_embed.get("album_title")).strip()


def parse_page(html: str, url: str) -> Release:
    """Convierte la página pública de un álbum o canción de Bandcamp en `Release`."""
    tralbum = _json_attr(_TRALBUM_RE, html)
    if not isinstance(tralbum, dict):
        raise BandcampError(_NO_DATA_MESSAGE)

    item_type = tralbum.get("item_type")
    if item_type == "album":
        kind = KIND_ALBUM
    elif item_type == "track":
        kind = KIND_TRACK
    else:
        raise BandcampError(_UNSUPPORTED_TYPE_MESSAGE)

    embed = _json_attr(_EMBED_RE, html)
    embed = embed if isinstance(embed, dict) else {}

    trackinfo = tralbum.get("trackinfo")
    if not isinstance(trackinfo, list) or not trackinfo:
        raise BandcampError(_EMPTY_RELEASE_MESSAGE)
    tracks = tuple(
        _track_from(data, position, kind)
        for position, data in enumerate(trackinfo, start=1)
    )

    return Release(
        service=SERVICE_BANDCAMP,
        kind=kind,
        url=url,
        title=_title_from(kind, tralbum, embed),
        artist=_text(tralbum.get("artist")).strip(),
        year=_year_from(tralbum),
        cover_url=_cover_from(html, tralbum),
        tracks=tracks,
    )


def _has_release_path(url: str) -> bool:
    """¿La ruta de `url` contiene `/album/` o `/track/`?"""
    try:
        path = urlsplit(url).path
    except ValueError:
        return False
    return "/album/" in path or "/track/" in path


def fetch_release(
    url: str, *, fetch_text: Callable[[str], str] | None = None
) -> Release:
    """Descarga la página de `url` y la convierte en `Release`.

    `fetch_text` permite inyectar el descargador en las pruebas; por defecto usa
    `web.fetch_text_curl`, que evita el antibot que Bandcamp sirve a `urllib`.
    """
    if detect_service(url) != SERVICE_BANDCAMP or not _has_release_path(url):
        raise BandcampError(
            "El enlace no es de un álbum ni de una canción de Bandcamp: " + url
        )
    get_text = fetch_text if fetch_text is not None else web.fetch_text_curl
    try:
        page = get_text(url)
    except web.WebError as exc:
        raise BandcampError(str(exc)) from exc
    if _ANTIBOT_MARKER in page and _TRALBUM_RE.search(page) is None:
        raise BandcampError(_ANTIBOT_MESSAGE)
    return parse_page(page, url)


def _track_url(result: object) -> str:
    """URL de la página del resultado si es una pista con `https://`; si no, `""`."""
    if not isinstance(result, dict) or result.get("type") != "t":
        return ""
    url = result.get("item_url_path")
    if isinstance(url, str) and url.startswith("https://"):
        return url
    return ""


def _results_from(body: str) -> list:
    """Lista `auto.results` del cuerpo del autocompletado; error si no lo es."""
    try:
        data = json.loads(body)
    except (TypeError, ValueError) as exc:
        raise BandcampError(_SEARCH_FORMAT_MESSAGE) from exc
    auto = data.get("auto") if isinstance(data, dict) else None
    results = auto.get("results") if isinstance(auto, dict) else None
    if not isinstance(results, list):
        raise BandcampError(_SEARCH_FORMAT_MESSAGE)
    return results


def _candidate_from(url: str, release: Release, band_name: str) -> Candidate:
    """Candidato de la única pista del lanzamiento de Bandcamp."""
    track = release.tracks[0]
    return Candidate(
        source=SOURCE_BANDCAMP,
        url=url,
        title=track.title,
        artist=release.artist or band_name,
        duration=track.duration,
        stream_url=track.stream_url,
    )


def search_tracks(
    query: str,
    *,
    post_json: Callable[[str, dict], str] | None = None,
    fetch_text: Callable[[str], str] | None = None,
) -> list[Candidate]:
    """Busca pistas de Bandcamp para `query` y devuelve las que tienen audio abierto.

    `post_json` y `fetch_text` permiten inyectar las llamadas de red en las
    pruebas; por defecto usan `web.post_json_curl` y el descargador de `fetch_release`.
    """
    post = post_json if post_json is not None else web.post_json_curl
    payload = {
        "search_text": query,
        "search_filter": "t",
        "full_page": False,
        "fan_id": None,
    }
    try:
        body = post(SEARCH_API, payload)
    except web.WebError as exc:
        raise BandcampError(str(exc)) from exc
    results = _results_from(body)

    selected: list[tuple[str, str]] = []
    for result in results:
        url = _track_url(result)
        if not url:
            continue
        selected.append((url, _text(result.get("band_name"))))
        if len(selected) >= SEARCH_LIMIT:
            break

    candidates: list[Candidate] = []
    for url, band_name in selected:
        try:
            release = fetch_release(url, fetch_text=fetch_text)
        except BandcampError:
            continue
        if release.kind != KIND_TRACK or not release.tracks:
            continue
        if not release.tracks[0].stream_url:
            continue
        candidates.append(_candidate_from(url, release, band_name))
    return candidates
