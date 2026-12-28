"""Traducción de metadatos de pistas de álbum a etiquetas ID3 y nombres de fichero."""

import re
from dataclasses import dataclass

UNKNOWN_ARTIST = "Desconocido"
UNKNOWN_TITLE = "Sin título"
MAX_PART_LENGTH = 80
_INVALID_CHARS = '<>:"/\\|?*'

_ARTIST_SEPARATOR = " - "
_TOPIC_SUFFIX = " - Topic"
_ALBUM_PREFIX = "Album - "
_FULL_ALBUM_LABEL = "full album"
# Coletilla final "full album" (sin distinguir mayúsculas): suelta, entre
# paréntesis o corchetes, con un "|" o "-" delante opcional.
_FULL_ALBUM_SUFFIX_RE = re.compile(
    r"\s*(?:[|\-]\s*)?[\(\[]?\s*"
    + re.escape(_FULL_ALBUM_LABEL)
    + r"\s*[\)\]]?\s*$",
    re.IGNORECASE,
)
_FILENAME_SUFFIX = ".mp3"
_FLAC_FOLDER_SUFFIX = " [FLAC]"
_FALLBACK_PART = "_"
_NARROW_NUMBER_DIGITS = 2
_WIDE_NUMBER_DIGITS = 3
_WIDE_NUMBER_MIN_TOTAL = 100

_INVALID_RE = re.compile("[" + re.escape(_INVALID_CHARS) + "\x00-\x1f]")
_WHITESPACE_RE = re.compile(r"\s+")
# Número de pista inicial con separador: "01. Intro", "3) X". No toca "1999"
# ni "99 Luftballons" (exige separador y espacio).
_TRACK_NUMBER_RE = re.compile(r"^\d{1,3}\s*[.)\-]\s+")


@dataclass(frozen=True)
class TrackTags:
    """Etiquetas de una pista; los campos desconocidos llevan el valor por defecto."""

    artist: str
    title: str
    album: str
    year: str
    track: int
    total: int
    album_artist: str = ""  # vacío: igual que `artist`


def _text(value: object) -> str:
    """Devuelve `value` si es `str`; en cualquier otro caso, cadena vacía."""
    return value if isinstance(value, str) else ""


def _artist_from_info(info: dict) -> tuple[str, bool]:
    """Artista y si procede de partir `title` por `" - "` (regla 4)."""
    artist = _text(info.get("artist")).strip()
    if artist:
        return artist, False

    artists = info.get("artists")
    if isinstance(artists, list):
        joined = ", ".join(item for item in artists if isinstance(item, str)).strip()
        if joined:
            return joined, False

    creator = _text(info.get("creator")).strip()
    if creator:
        return creator, False

    title = _text(info.get("title"))
    if _ARTIST_SEPARATOR in title:
        left = title.split(_ARTIST_SEPARATOR, 1)[0].strip()
        if left:
            return left, True

    for key in ("uploader", "channel"):
        candidate = _text(info.get(key)).strip()
        if candidate:
            if candidate.endswith(_TOPIC_SUFFIX):
                candidate = candidate[: -len(_TOPIC_SUFFIX)].strip()
            if candidate:
                return candidate, False

    return UNKNOWN_ARTIST, False


def strip_track_number(title: str) -> str:
    """Quita un número de pista inicial con separador (`"01. Intro"` → `"Intro"`)."""
    return _TRACK_NUMBER_RE.sub("", title)


def _title_from_info(info: dict, artist: str, artist_from_title: bool) -> str:
    """Título de la pista aplicando las reglas en orden."""
    track = _text(info.get("track")).strip()
    if track:
        return track

    title = _text(info.get("title"))
    if artist_from_title:
        right = title.split(_ARTIST_SEPARATOR, 1)[1].strip()
        if right:
            return strip_track_number(right)

    title = title.strip()
    if title:
        prefix = artist + _ARTIST_SEPARATOR
        if title.startswith(prefix):
            title = title[len(prefix) :].strip()
        if title:
            return strip_track_number(title)

    return UNKNOWN_TITLE


def _strip_artist_prefix(text: str, artist: str) -> str:
    """Quita el prefijo ``"<artista> - "`` si coincide (sin distinguir mayúsculas)."""
    prefix = artist + _ARTIST_SEPARATOR
    if text.lower().startswith(prefix.lower()):
        return text[len(prefix) :].strip()
    return text


def _clean_playlist_album(
    playlist: str, chosen: str | None, detected: str
) -> str:
    """Limpia el álbum: coletilla "full album" y prefijo del artista.

    El prefijo se prueba primero con el artista elegido del álbum y, si no
    coincide, con el artista detectado de la propia pista.
    """
    without_suffix = _FULL_ALBUM_SUFFIX_RE.sub("", playlist).strip()
    chosen_prefix = (chosen + _ARTIST_SEPARATOR).lower() if chosen else ""
    if chosen_prefix and without_suffix.lower().startswith(chosen_prefix):
        return _strip_artist_prefix(without_suffix, chosen).strip()
    return _strip_artist_prefix(without_suffix, detected).strip()


def _album_from_info(info: dict, chosen: str | None, detected: str) -> str:
    """Álbum tomado de `album` o, si no, de `playlist_title` ya limpio."""
    album = _text(info.get("album")).strip()
    if album:
        return album

    playlist = _text(info.get("playlist_title")).strip()
    if not playlist:
        return ""
    if playlist.startswith(_ALBUM_PREFIX):
        playlist = playlist[len(_ALBUM_PREFIX) :].strip()
    cleaned = _clean_playlist_album(playlist, chosen, detected)
    return cleaned or playlist


def _year_from_info(info: dict) -> str:
    """Año (4 cifras) de `upload_date`, cadena `"YYYYMMDD"`; si no, `""`."""
    upload_date = info.get("upload_date")
    if isinstance(upload_date, str) and len(upload_date) == 8 and upload_date.isdigit():
        return upload_date[:4]
    return ""


def _year_from_release_year(info: dict) -> str:
    """Año de `release_year`, que yt-dlp puede dar como texto o entero."""
    value = info.get("release_year")
    if isinstance(value, bool):
        return ""
    text = str(value).strip() if value is not None else ""
    return text if len(text) == 4 and text.isdigit() else ""


def _track_from_info(info: dict) -> int:
    """Número de pista desde `playlist_index` (int >= 1, no bool); si no, 0."""
    index = info.get("playlist_index")
    if isinstance(index, int) and not isinstance(index, bool) and index >= 1:
        return index
    return 0


def tags_from_info(
    info: dict, *, total: int, artist: str | None = None
) -> TrackTags:
    """Convierte el diccionario de yt-dlp de una pista en `TrackTags`.

    Cualquier clave puede faltar o valer `None`. `total` es el número de pistas
    del álbum; se copia tal cual. Si `artist` trae texto, se impone como artista
    de la pista (artista común del álbum); el título se calcula siempre con el
    artista detectado de la propia pista.
    """
    detected, artist_from_title = _artist_from_info(info)
    chosen = artist.strip() if isinstance(artist, str) else ""
    return TrackTags(
        artist=chosen or detected,
        title=_title_from_info(info, detected, artist_from_title),
        album=_album_from_info(info, chosen or None, detected),
        year=_year_from_info(info),
        track=_track_from_info(info),
        total=total,
    )


def solo_tags_from_info(info: dict) -> TrackTags:
    """Etiquetas de un audio suelto descargado de un enlace genérico.

    Título de `track` o `title`; artista de `artist`, `creator` o
    `uploader`/`channel`; álbum solo si existe; año de `release_year` o del año
    de `upload_date`. Sin número de pista ni total.
    """
    title = _text(info.get("track")).strip() or _text(info.get("title")).strip()
    artist = (
        _text(info.get("artist")).strip()
        or _text(info.get("creator")).strip()
        or _text(info.get("uploader")).strip()
        or _text(info.get("channel")).strip()
    )
    return TrackTags(
        artist=artist or UNKNOWN_ARTIST,
        title=title or UNKNOWN_TITLE,
        album=_text(info.get("album")).strip(),
        year=_year_from_release_year(info) or _year_from_info(info),
        track=0,
        total=0,
    )


def artist_candidates(tags: list[TrackTags]) -> list[tuple[str, int]]:
    """Artistas distintos del álbum para preguntar al usuario.

    Agrupa por ``artist.strip().casefold()``, descartando ``UNKNOWN_ARTIST`` y
    los vacíos. Cada grupo da ``(nombre, n)``, con la grafía de la primera pista
    del grupo y su número de pistas. Orden: ``n`` descendente y, a igualdad,
    primera aparición.
    """
    unknown = UNKNOWN_ARTIST.casefold()
    groups: dict[str, tuple[str, int]] = {}
    for tag in tags:
        name = tag.artist.strip()
        key = name.casefold()
        if not name or key == unknown:
            continue
        if key in groups:
            display, count = groups[key]
            groups[key] = (display, count + 1)
        else:
            groups[key] = (name, 1)
    return sorted(groups.values(), key=lambda group: group[1], reverse=True)


def sanitize_filename_part(text: str) -> str:
    """Convierte `text` en una parte de nombre de fichero válida en Windows."""
    cleaned = _INVALID_RE.sub(_FALLBACK_PART, text)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned)
    cleaned = cleaned.strip(" .")
    cleaned = cleaned[:MAX_PART_LENGTH].strip(" .")
    return cleaned or _FALLBACK_PART


def track_filename(tags: TrackTags, ext: str = _FILENAME_SUFFIX) -> str:
    """Nombre `NN - Artista - Canción<ext>`, sin número si `track` es 0."""
    artist = sanitize_filename_part(tags.artist)
    title = sanitize_filename_part(tags.title)
    if tags.track == 0:
        return f"{artist}{_ARTIST_SEPARATOR}{title}{ext}"

    if tags.total >= _WIDE_NUMBER_MIN_TOTAL:
        digits = _WIDE_NUMBER_DIGITS
    else:
        digits = _NARROW_NUMBER_DIGITS
    number = str(tags.track).zfill(digits)
    return (
        f"{number}{_ARTIST_SEPARATOR}{artist}"
        f"{_ARTIST_SEPARATOR}{title}{ext}"
    )


def album_folder_name(tags: TrackTags, *, flac: bool = False) -> str:
    """Nombre ``Artista - Año - Álbum``, omitiendo año o álbum vacíos.

    El artista es el del álbum si lo hay. Con `flac` añade `` [FLAC]`` al final,
    sin sanear ni recortar.
    """
    parts = [sanitize_filename_part(tags.album_artist or tags.artist)]
    if tags.year:
        parts.append(sanitize_filename_part(tags.year))
    if tags.album:
        parts.append(sanitize_filename_part(tags.album))
    name = _ARTIST_SEPARATOR.join(parts)
    return name + _FLAC_FOLDER_SUFFIX if flac else name
