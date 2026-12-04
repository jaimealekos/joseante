"""Comparación de candidatos de audio con una pista conocida.

Funciones puras, sin E/S: normalización de textos, limpieza de títulos,
clasificación de candidatos en coincidencia segura o dudosa, ordenación y
asignación de candidatos a las pistas de un lanzamiento.
"""

import math
import re
import unicodedata
from dataclasses import dataclass

SOURCE_YTMUSIC = "ytmusic"
SOURCE_YOUTUBE = "youtube"
SOURCE_SOUNDCLOUD = "soundcloud"
SOURCE_BANDCAMP = "bandcamp"
SOURCE_MANUAL = "manual"  # enlace pegado por el usuario
SOURCE_SOULSEEK = "soulseek"
SOURCE_LABELS = {
    SOURCE_YTMUSIC: "YouTube Music",
    SOURCE_YOUTUBE: "YouTube",
    SOURCE_SOUNDCLOUD: "SoundCloud",
    SOURCE_BANDCAMP: "Bandcamp",
    SOURCE_MANUAL: "Enlace",
    SOURCE_SOULSEEK: "Soulseek",
}

SURE_DIFF = 3.0  # segundos: diferencia máxima para una coincidencia segura
DOUBT_DIFF = 8.0  # segundos: más diferencia = candidato descartado
LEVEL_SURE = "sure"
LEVEL_DOUBT = "doubt"
FORBIDDEN_WORDS = (
    "live",
    "en vivo",
    "directo",
    "cover",
    "karaoke",
    "remix",
    "instrumental",
    "sped up",
    "slowed",
    "reverb",
    "nightcore",
    "8d",
    "acoustic",
    "acústico",
    "reaction",
    "tutorial",
    "lyrics video",
)

_ARTIST_SEPARATOR = ", "
_TITLE_SEPARATOR = " - "
_TOPIC_SUFFIX = " - Topic"
_MAX_ALBUM_HITS = 2

_SCORE_TITLE = 10.0
_SCORE_HALF = 5.0  # coincidencia parcial de título y bonus de artista
_SCORE_SOURCE_YTMUSIC = 3.0
_SCORE_TOPIC = 3.0
_SCORE_OFFICIAL_AUDIO = 2.0
_SCORE_DURATION_FACTOR = 0.5
_SCORE_NO_DURATION = 4.0
_TITLE_MIN_FACTOR = 2

_OFFICIAL_AUDIO_PHRASES = ("official audio", "audio oficial")

# Palabras que delatan una coletilla del título (remaster, versión, edición...).
_TAG_WORDS = (
    "feat",
    "ft.",
    "with",
    "remaster",
    "version",
    "versión",
    "edit",
    "mono",
    "stereo",
    "bonus",
)
# Palabras que, tras el primer " - ", indican que lo que sigue no es el título.
_TRAILING_WORDS = _TAG_WORDS + ("live", "en vivo", "mix")


def _word_pattern(words):
    """Alternancia que casa cada palabra suelta, nunca dentro de otra."""
    return "|".join(r"(?<!\w)" + re.escape(word) + r"(?!\w)" for word in words)


_TAG_CONTENT = "(?:" + _word_pattern(_TAG_WORDS) + ")"
_BRACKET_RE = re.compile(
    r"\s*[\(\[]\s*[^\)\]]*?" + _TAG_CONTENT + r"[^\)\]]*[\)\]]",
    re.IGNORECASE,
)
_TRAILING_RE = re.compile(_word_pattern(_TRAILING_WORDS), re.IGNORECASE)
_YEAR_RE = re.compile(r"\b\d{4}\b")


@dataclass(frozen=True)
class Candidate:
    """Candidato de audio de cualquier fuente."""

    source: str
    url: str
    title: str
    artist: str
    duration: float
    stream_url: str = ""
    user: str = ""
    remote_path: str = ""
    size: int = -1
    ext: str = ""
    bitrate: int = 0
    free: bool = False
    speed: int = 0
    queue: int = 0


@dataclass(frozen=True)
class Match:
    """Candidato clasificado contra una pista conocida."""

    candidate: Candidate
    level: str
    score: float
    duration_diff: float


@dataclass(frozen=True)
class AlbumHit:
    """Álbum encontrado en YouTube Music para el diálogo de confirmación."""

    browse_id: str
    title: str
    artist: str
    year: str


def norm(text: str) -> str:
    """Minúsculas, sin tildes y solo palabras alfanuméricas separadas por espacios."""
    decomposed = unicodedata.normalize("NFKD", text)
    without_marks = "".join(c for c in decomposed if not unicodedata.combining(c))
    folded = without_marks.casefold()
    spaced = "".join(c if c.isalnum() else " " for c in folded)
    return " ".join(spaced.split())


def _has_phrase(text: str, phrase: str) -> bool:
    """¿Aparece `phrase` como secuencia de palabras completas en `text` normalizado?"""
    return bool(phrase) and f" {phrase} " in f" {text} "


def _is_trailing_noise(text: str) -> bool:
    """¿El texto tras ``" - "`` contiene una coletilla, "live"/"mix" o un año?"""
    if _TRAILING_RE.search(text):
        return True
    return bool(_YEAR_RE.search(text))


def clean_title(title: str) -> str:
    """Quita del título lo que no forma parte del nombre de la canción.

    Primero elimina paréntesis o corchetes con coletillas; después corta desde
    el primer ``" - "`` si lo que sigue parece una coletilla. Si el resultado
    queda vacío, devuelve el título original con espacios colapsados.
    """
    text = _BRACKET_RE.sub(" ", title)

    index = text.find(_TITLE_SEPARATOR)
    if index != -1:
        trailing = text[index + len(_TITLE_SEPARATOR) :]
        if _is_trailing_noise(trailing):
            text = text[:index]

    cleaned = " ".join(text.split())
    return cleaned or " ".join(title.split())


def first_artist(artist: str) -> str:
    """Primer artista de una lista separada por ``", "``."""
    return artist.split(_ARTIST_SEPARATOR, 1)[0].strip()


def build_query(artist: str, title: str, *, suffix: str = "") -> str:
    """Consulta de búsqueda con el primer artista, el título limpio y el sufijo."""
    parts = [first_artist(artist), clean_title(title), suffix]
    joined = " ".join(part.strip() for part in parts if part.strip())
    return " ".join(joined.split())


def classify(candidate: Candidate, artist: str, title: str, duration: float) -> Match | None:
    """Clasifica `candidate` contra la pista conocida; `None` si se descarta.

    Descarta por diferencia de duración, palabras prohibidas del título o
    coincidencia de título o artista insuficiente. En otro caso devuelve el
    `Match` con su nivel, su puntuación y su diferencia de duración.
    """
    ct = norm(candidate.title)
    tt = norm(clean_title(title))
    raw = norm(title)
    ta = norm(first_artist(artist))
    ca = norm(candidate.artist)

    if duration > 0 and candidate.duration > 0:
        diff = abs(candidate.duration - duration)
    else:
        diff = math.inf
    if diff != math.inf and diff > DOUBT_DIFF:
        return None

    for word in FORBIDDEN_WORDS:
        normalized = norm(word)
        if _has_phrase(ct, normalized) and not _has_phrase(raw, normalized):
            return None

    words = tt.split()
    if not words:
        return None
    ct_words = ct.split()
    found = sum(1 for word in words if word in ct_words)
    if found * _TITLE_MIN_FACTOR < len(words):
        return None
    title_ok = found == len(words)

    artist_ok = bool(ta) and (_has_phrase(ct, ta) or _has_phrase(ca, ta))

    if diff <= SURE_DIFF and title_ok and artist_ok:
        level = LEVEL_SURE
    else:
        level = LEVEL_DOUBT

    score = _SCORE_TITLE if title_ok else _SCORE_HALF * found / len(words)
    if artist_ok:
        score += _SCORE_HALF
    if candidate.source == SOURCE_YTMUSIC:
        score += _SCORE_SOURCE_YTMUSIC
    if candidate.artist.endswith(_TOPIC_SUFFIX):
        score += _SCORE_TOPIC
    if any(_has_phrase(ct, phrase) for phrase in _OFFICIAL_AUDIO_PHRASES):
        score += _SCORE_OFFICIAL_AUDIO
    if diff != math.inf:
        score -= _SCORE_DURATION_FACTOR * diff
    else:
        score -= _SCORE_NO_DURATION

    return Match(candidate, level, score, diff)


def rank(matches: list[Match]) -> list[Match]:
    """Ordena seguras antes que dudosas y, dentro de cada nivel, por puntuación."""
    return sorted(
        matches,
        key=lambda match: (0 if match.level == LEVEL_SURE else 1, -match.score),
    )


def merge(old: list[Match], new: list[Match]) -> list[Match]:
    """Une dos listas sin repetir `candidate.url` (se queda la primera aparición)."""
    seen: set[str] = set()
    result: list[Match] = []
    for match in [*old, *new]:
        if match.candidate.url in seen:
            continue
        seen.add(match.candidate.url)
        result.append(match)
    return rank(result)


def pick_album(hits: list[AlbumHit], artist: str, album: str) -> list[AlbumHit]:
    """Álbumes que coinciden en título (y artista si se conoce); como mucho dos."""
    album_norm = norm(clean_title(album))
    artist_norm = norm(first_artist(artist))
    picked: list[AlbumHit] = []
    for hit in hits:
        hit_title = norm(hit.title)
        if not (
            hit_title == album_norm
            or _has_phrase(hit_title, album_norm)
            or _has_phrase(album_norm, hit_title)
        ):
            continue
        if artist_norm:
            hit_artist = norm(hit.artist)
            if not (_has_phrase(hit_artist, artist_norm) or _has_phrase(artist_norm, hit_artist)):
                continue
        picked.append(hit)
        if len(picked) == _MAX_ALBUM_HITS:
            break
    return picked


def match_album(
    tracks: list[tuple[str, str, float]],
    album_tracks: list[Candidate],
) -> list[Match | None]:
    """Asigna a cada pista el mejor candidato libre, sin reutilizar ninguno."""
    available = list(album_tracks)
    result: list[Match | None] = []
    for artist, title, duration in tracks:
        matches = [
            match
            for candidate in available
            if (match := classify(candidate, artist, title, duration)) is not None
        ]
        if not matches:
            result.append(None)
            continue
        best = rank(matches)[0]
        result.append(best)
        available.remove(best.candidate)
    return result
