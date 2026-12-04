"""Metadatos de una canción o un set de SoundCloud mediante yt-dlp.

Pide el JSON del enlace con ``yt-dlp -J`` (sin ``--flat-playlist``, porque hace
falta la duración de cada pista) y lo normaliza a ``release.Release``. Cada pista
guarda su ``webpage_url`` como ``source_url`` para bajarla directamente por el
carril de SoundCloud.
"""

import json
import re
from typing import Callable, Sequence

from . import proc
from .release import (
    KIND_ALBUM,
    KIND_TRACK,
    SERVICE_SOUNDCLOUD,
    Release,
    ReleaseTrack,
    detect_service,
)
from .trackmatch import SOURCE_SOUNDCLOUD

NO_DATA_MESSAGE = (
    "SoundCloud no devolvió los datos esperados; comprueba que el enlace es de "
    "una canción o un set."
)
EMPTY_RELEASE_MESSAGE = "El lanzamiento de SoundCloud no tiene pistas."
FORMAT_MESSAGE = "SoundCloud devolvió un JSON que no se pudo leer."

_YEAR_RE = re.compile(r"\d{4}")
_ARTIST_SEPARATOR = " - "


class SoundCloudError(Exception):
    """No se pudieron obtener los datos de SoundCloud."""


def _text(value: object) -> str:
    """Devuelve `value` si es `str`; en cualquier otro caso, cadena vacía."""
    return value if isinstance(value, str) else ""


def _year(data: dict) -> str:
    """Año de `release_date` o, si falta, de `upload_date`; `""` si no hay."""
    for key in ("release_date", "upload_date"):
        match = _YEAR_RE.search(_text(data.get(key)))
        if match is not None:
            return match.group(0)
    return ""


def _cover(data: dict) -> str:
    """URL de la miniatura mayor; si no hay lista, `thumbnail`; si no, `""`."""
    thumbnails = data.get("thumbnails")
    if isinstance(thumbnails, list):
        valid = [
            item
            for item in thumbnails
            if isinstance(item, dict) and _text(item.get("url")).strip()
        ]
        if valid:
            chosen = max(
                valid,
                key=lambda item: (
                    _int(item.get("width")) * _int(item.get("height")),
                    _int(item.get("width")),
                    _int(item.get("height")),
                ),
            )
            return _text(chosen.get("url")).strip()
    return _text(data.get("thumbnail")).strip()


def _int(value: object) -> int:
    """Entero no negativo; 0 si no es un número usable."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(value, 0)
    return 0


def _duration(value: object) -> float:
    """Segundos de duración; 0.0 si falta o no es un número válido."""
    if isinstance(value, bool) or value is None or value == "":
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _split_title(title: str, uploader: str) -> tuple[str, str]:
    """``(artista, título)``; sin « - » en el título, artista es el uploader."""
    track_title, separator, rest = title.partition(_ARTIST_SEPARATOR)
    if separator and track_title.strip() and rest.strip():
        return track_title.strip(), rest.strip()
    return uploader.strip(), title.strip()


def _track(data: object, position: int, uploader: str) -> ReleaseTrack:
    """Pista de un elemento del set o del propio JSON de una canción suelta."""
    info = data if isinstance(data, dict) else {}
    track_uploader = _text(info.get("uploader")).strip() or uploader
    artist, title = _split_title(_text(info.get("title")).strip(), track_uploader)
    return ReleaseTrack(
        title=title,
        artist=artist,
        number=position,
        duration=_duration(info.get("duration")),
        source_url=_text(info.get("webpage_url")).strip(),
        source=SOURCE_SOUNDCLOUD,
    )


def _parse_json(payload: object, url: str) -> Release:
    """Convierte el JSON de yt-dlp en el lanzamiento normalizado."""
    if not isinstance(payload, dict):
        raise SoundCloudError(NO_DATA_MESSAGE)

    is_set = payload.get("_type") == "playlist"
    uploader = _text(payload.get("uploader")).strip()
    if is_set:
        entries = payload.get("entries")
        if not isinstance(entries, list) or not entries:
            raise SoundCloudError(EMPTY_RELEASE_MESSAGE)
        tracks = tuple(
            _track(entry, position, uploader)
            for position, entry in enumerate(entries, start=1)
            if isinstance(entry, dict)
        )
        if not tracks:
            raise SoundCloudError(EMPTY_RELEASE_MESSAGE)
        title = _text(payload.get("title")).strip()
        artist = uploader
        kind = KIND_ALBUM
    else:
        track = _track(payload, 1, uploader)
        tracks = (track,)
        title = track.title
        artist = track.artist
        kind = KIND_TRACK

    return Release(
        service=SERVICE_SOUNDCLOUD,
        kind=kind,
        url=url,
        title=title,
        artist=artist,
        year=_year(payload),
        cover_url=_cover(payload),
        tracks=tracks,
    )


def _error_from(result: proc.ProcessResult) -> SoundCloudError:
    """Error con la última línea de stderr, o el código si no dijo nada."""
    lines = [line.strip() for line in (result.stderr or "").splitlines() if line.strip()]
    detail = lines[-1] if lines else f"yt-dlp salió con código {result.returncode}"
    return SoundCloudError(f"No se pudo leer SoundCloud: {detail}")


def fetch_release(
    url: str, *, run: Callable[[Sequence[str]], proc.ProcessResult] = proc.run_streaming
) -> Release:
    """Lee un enlace de SoundCloud con yt-dlp y devuelve su `Release`.

    `run` permite inyectar el ejecutor en las pruebas; por defecto usa
    `proc.run_streaming`.
    """
    if detect_service(url) != SERVICE_SOUNDCLOUD:
        raise SoundCloudError(f"El enlace no es de SoundCloud: {url}")
    try:
        result = run(["yt-dlp", "-J", url])
    except (OSError, proc.ProcessTimeoutError) as exc:
        raise SoundCloudError(f"No se pudo leer SoundCloud: {exc}") from exc
    if result.returncode != 0:
        raise _error_from(result)
    try:
        payload = json.loads(result.stdout)
    except (TypeError, ValueError) as exc:
        raise SoundCloudError(FORMAT_MESSAGE) from exc
    return _parse_json(payload, url)
