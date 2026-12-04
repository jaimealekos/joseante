"""Búsqueda en YouTube o SoundCloud y devolución de los resultados como candidatos.

No puntúa ni elige: solo lanza la búsqueda con yt-dlp y traduce cada línea al
`trackmatch.Candidate` correspondiente. La comparación vive en `trackmatch`.
"""

import math
import threading

from . import proc
from .trackmatch import SOURCE_SOUNDCLOUD, SOURCE_YOUTUBE, Candidate

SEARCH_RESULTS = 8  # resultados que se piden por búsqueda
SEARCH_TIMEOUT = 60.0  # segundos por búsqueda
PREFIX_YOUTUBE = "ytsearch"
PREFIX_SOUNDCLOUD = "scsearch"
WATCH_URL = "https://www.youtube.com/watch?v={id}"

# Formato de --print: 5 campos separados por tabulador, el título al final.
_FIELD_COUNT = 5
_PRINT_FIELDS = "%(id)s\t%(duration)s\t%(channel,uploader)s\t%(webpage_url,url)s\t%(title)s"

_NAMES = {
    PREFIX_YOUTUBE: "YouTube",
    PREFIX_SOUNDCLOUD: "SoundCloud",
}


class MatchError(Exception):
    """No se pudo completar la búsqueda en la fuente pedida."""


def parse_candidates(stdout_lines: list[str], prefix: str) -> list[Candidate]:
    """Traduce las líneas de ``--print`` en candidatos, conservando el orden.

    Cada línea tiene 5 campos separados por tabulador; se parte con
    ``split("\\t", _FIELD_COUNT - 1)`` para que el título pueda contener tabuladores.
    Se ignoran las líneas vacías, con menos de 5 campos y con id vacío o ``"NA"``.
    Una duración ``"NA"``, no numérica o no finita se traduce a ``0.0``; un canal
    ``"NA"`` se traduce a cadena vacía.
    """
    candidates: list[Candidate] = []
    for line in stdout_lines:
        parts = line.split("\t", _FIELD_COUNT - 1)
        if len(parts) < _FIELD_COUNT:
            continue
        video_id, raw_duration, raw_channel, raw_url, title = parts
        if not video_id or video_id == "NA":
            continue
        try:
            duration = float(raw_duration)
        except ValueError:
            duration = 0.0
        if not math.isfinite(duration):
            duration = 0.0
        channel = "" if raw_channel == "NA" else raw_channel

        if prefix == PREFIX_YOUTUBE:
            candidates.append(
                Candidate(
                    source=SOURCE_YOUTUBE,
                    url=WATCH_URL.format(id=video_id),
                    title=title,
                    artist=channel,
                    duration=duration,
                )
            )
        elif prefix == PREFIX_SOUNDCLOUD and raw_url.startswith("http"):
            candidates.append(
                Candidate(
                    source=SOURCE_SOUNDCLOUD,
                    url=raw_url,
                    title=title,
                    artist=channel,
                    duration=duration,
                )
            )
    return candidates


def search(
    prefix: str,
    query: str,
    *,
    results: int = SEARCH_RESULTS,
    cancel: threading.Event | None = None,
    yt_dlp: str = "yt-dlp",
) -> list[Candidate]:
    """Busca ``query`` en la fuente indicada por ``prefix`` y devuelve candidatos.

    Puede devolver una lista vacía. Lanza ``ValueError`` si ``prefix`` no es una
    de las fuentes conocidas, y ``MatchError`` si la búsqueda se cancela, tarda
    demasiado, falla sin resultados o no encuentra yt-dlp.
    """
    if prefix not in _NAMES:
        raise ValueError(f"Prefijo de búsqueda desconocido: {prefix}")
    name = _NAMES[prefix]

    lines: list[str] = []
    args = [
        yt_dlp,
        "--flat-playlist",
        "--no-warnings",
        "--print",
        _PRINT_FIELDS,
        f"{prefix}{results}:{query}",
    ]
    try:
        result = proc.run_streaming(
            args, on_line=lines.append, cancel=cancel, timeout=SEARCH_TIMEOUT
        )
    except proc.ProcessTimeoutError:
        if cancel is not None and cancel.is_set():
            raise MatchError("cancelado") from None
        raise MatchError(f"La búsqueda en {name} tardó demasiado.") from None
    except FileNotFoundError:
        raise MatchError(
            "No se encontró yt-dlp. Ponlo en el PATH o junto al programa."
        ) from None

    if cancel is not None and cancel.is_set():
        raise MatchError("cancelado")

    candidates = parse_candidates(lines, prefix)
    if result.returncode != 0 and not candidates:
        stderr_lines = result.stderr.strip().splitlines()
        detail = stderr_lines[-1] if stderr_lines else f"código de salida {result.returncode}"
        raise MatchError(f"La búsqueda en {name} falló: {detail}")
    return candidates
