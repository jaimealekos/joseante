"""Conversión de las fuentes de Soulseek en candidatos clasificados.

Funciones puras, sin E/S: traducen cada `puntuacion.Fuente` que llega del puente
a `trackmatch.Candidate` y los ordenan para una pista o para un disco entero.
"""

import os
from dataclasses import replace
from itertools import islice
from typing import Iterable

from .album import strip_track_number
from .soulseek import QUALITY_ANY
from .trackmatch import (
    LEVEL_SURE,
    SOURCE_SOULSEEK,
    Candidate,
    Match,
    classify,
    match_album,
    rank,
)

ALLOWED_EXTENSIONS = (".flac", ".mp3")
MAX_ALBUM_SOURCES = 5
ALBUM_SOURCE_PENALTY = 1000  # por posición: separa las fuentes sea cual sea su puntuación

_NETWORK_SEPARATOR = "\\"
_EXT_FLAC = ".flac"

_POINTS_FLAC = 40
_POINTS_MP3_HIGH = 30
_POINTS_MP3_MEDIUM = 20
_POINTS_MP3_LOW = 10
_BITRATE_HIGH = 320  # kbps
_BITRATE_MEDIUM = 256  # kbps

_POINTS_FREE = 3.0
_POINTS_SPEED_MAX = 3.0
_SPEED_FULL_POINTS = 1_000_000  # bytes por segundo que valen todos los puntos
_POINTS_QUEUE_MAX = 3.0
_QUEUE_DIVISOR = 10  # puestos de cola por punto restado


def track_candidates(sources: Iterable[dict]) -> list[Candidate]:
    """Un `Candidate` por cada fichero de extensión admitida de las fuentes."""
    candidates: list[Candidate] = []
    for source in sources:
        artist = source["carpeta"].replace(_NETWORK_SEPARATOR, " ")
        for file in source["ficheros"]:
            stem, extension = os.path.splitext(file["nombre"])
            ext = extension.lower()
            if ext not in ALLOWED_EXTENSIONS:
                continue
            candidates.append(
                Candidate(
                    source=SOURCE_SOULSEEK,
                    url=f"slsk://{source['usuario']}/{file['ruta']}",
                    title=strip_track_number(stem),
                    artist=artist,
                    duration=file.get("duracion", 0),
                    user=source["usuario"],
                    remote_path=file["ruta"],
                    size=file["tamano"],
                    ext=ext,
                    bitrate=file.get("bitrate", 0),
                    free=source["libre"],
                    speed=source["velocidad"],
                    queue=source["cola"],
                )
            )
    return candidates


def _quality_points(candidate: Candidate, quality: str) -> int:
    """Puntos por formato y bitrate; con `QUALITY_ANY` el formato no cuenta."""
    if quality == QUALITY_ANY:
        return 0
    if candidate.ext == _EXT_FLAC:
        return _POINTS_FLAC
    if candidate.bitrate >= _BITRATE_HIGH:
        return _POINTS_MP3_HIGH
    if candidate.bitrate >= _BITRATE_MEDIUM:
        return _POINTS_MP3_MEDIUM
    return _POINTS_MP3_LOW


def _peer_points(candidate: Candidate) -> float:
    """Puntos por el estado del otro usuario: libre, velocidad y cola."""
    points = _POINTS_FREE if candidate.free else 0.0
    points += min(_POINTS_SPEED_MAX, candidate.speed / _SPEED_FULL_POINTS * _POINTS_SPEED_MAX)
    points -= min(_POINTS_QUEUE_MAX, candidate.queue / _QUEUE_DIVISOR)
    return points


def rank_track(
    sources: Iterable[dict],
    artist: str,
    title: str,
    duration: float,
    quality: str,
) -> list[Match]:
    """Clasifica los ficheros contra una pista y los ordena con calidad y estado del par."""
    matches: list[Match] = []
    for candidate in track_candidates(sources):
        match = classify(candidate, artist, title, duration)
        if match is None:
            continue
        bonus = _quality_points(candidate, quality) + _peer_points(candidate)
        matches.append(replace(match, score=match.score + bonus))
    return rank(matches)


def _sure_count(matches: list[Match | None]) -> int:
    """Número de pistas con coincidencia segura."""
    return sum(1 for match in matches if match is not None and match.level == LEVEL_SURE)


def rank_album(
    sources: Iterable[dict],
    tracks: list[tuple[str, str, float]],
    quality: str,
) -> list[list[Match]]:
    """Por cada pista, el `Match` de la fuente elegida y detrás los de las demás.

    Elige, entre las `MAX_ALBUM_SOURCES` primeras, la fuente con más seguras y, a
    igualdad, la primera: así el disco sale entero del mismo usuario y carpeta.
    `quality` no interviene: el contrato decide solo por seguras y por el orden de
    las fuentes, que el puente ya entrega puntuadas con esa calidad.
    """
    per_source = [
        match_album(tracks, track_candidates([source]))
        for source in islice(sources, MAX_ALBUM_SOURCES)
    ]
    sure_counts = [_sure_count(matches) for matches in per_source]
    chosen = max(range(len(per_source)), key=sure_counts.__getitem__, default=0)
    ordered = per_source[chosen : chosen + 1] + per_source[:chosen] + per_source[chosen + 1 :]
    return [
        [
            replace(
                matches[index],
                score=matches[index].score - ALBUM_SOURCE_PENALTY * position,
            )
            for position, matches in enumerate(ordered)
            if matches[index] is not None
        ]
        for index in range(len(tracks))
    ]
