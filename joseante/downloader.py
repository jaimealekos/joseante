"""Invocación de yt-dlp para bajar vídeo y audio, con parseo del progreso."""

import json
import re
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import proc
from .config import DEFAULT_SUBTITLE_LANGS
from .cookies import CookieSource
from .progress import (
    ProgressCallback,
    StageProgress,
    clamp_fraction,
    fraction_from_percent,
)

# Campos de yt-dlp que se imprimen como JSON por cada fichero terminado.
INFO_FIELDS = (
    "filepath",
    "title",
    "track",
    "artist",
    "artists",
    "creator",
    "uploader",
    "channel",
    "album",
    "playlist_title",
    "upload_date",
    "playlist_index",
    "abr",
)

_SPEED_PATTERN = re.compile(r"^([\d.]+)\s*([KMG]?i?B)/s$")
_SPEED_UNITS = {
    "B": 1.0,
    "KB": 1000.0,
    "MB": 1000.0**2,
    "GB": 1000.0**3,
    "KiB": 1024.0,
    "MiB": 1024.0**2,
    "GiB": 1024.0**3,
}
# Prefijo de la línea que yt-dlp imprime con el título antes de bajar cada
# elemento; con él la bitácora nombra el vídeo sin esperar a que termine.
TITLE_PREFIX = "joseante-title:"
_TITLE_TEMPLATE = "before_dl:" + TITLE_PREFIX + "%(title)s"
_PRINT_TEMPLATE = "after_move:%(.{" + ",".join(INFO_FIELDS) + "})j"


class DownloadError(Exception):
    """yt-dlp no completó la descarga."""


@dataclass(frozen=True)
class DownloadedItem:
    """Fichero descargado con los metadatos que informó yt-dlp."""

    path: Path                    # fichero descargado (tras merge/move)
    info: dict = field(default_factory=dict)   # JSON de yt-dlp del elemento
    thumbnail: Path | None = None  # miniatura .jpg junto al fichero, si existe


def build_command(
    url: str,
    *,
    output_dir: Path,
    cookie_source: CookieSource,
    path_file: Path,
    audio_only: bool = False,
    playlist: bool = False,
    with_thumbnail: bool = False,
    prefer_h264: bool = False,
    video_quality: str = "max",
    subtitles: bool = False,
    subtitle_langs: str = DEFAULT_SUBTITLE_LANGS,
    section_from: str = "",
    section_to: str = "",
    yt_dlp: str = "yt-dlp",
) -> list[str]:
    """Construye la orden de yt-dlp según alcance, formato, miniatura y recorte.

    yt-dlp escribe en ``path_file`` (UTF-8) una línea JSON por cada fichero
    terminado; se evita así que la consola de Windows (cp1252) destroce los
    nombres con acentos o signos tipográficos.
    """
    command = [
        yt_dlp,
        "--newline",
        # Fuerza el progreso aunque stdout no sea una consola (lo es: va por
        # tubería). Sin esto yt-dlp no emite ninguna línea "download:".
        "--progress",
        # Salida en UTF-8: el título impreso por --print llega con acentos y
        # emojis intactos (la consola de Windows es cp1252).
        "--encoding",
        "utf-8",
        # Solucionador JS de YouTube (retos n/sig) descargado de GitHub; sin él
        # solo quedan imágenes y falla "Requested format is not available".
        "--remote-components",
        "ejs:github",
    ]
    if playlist:
        # Un vídeo privado o borrado no aborta el resto de la lista.
        command += ["--yes-playlist", "--ignore-errors"]
    else:
        # Una URL watch?v=X&list=Y baja solo X; una playlist pura, solo el
        # primer elemento. Nunca se baja una playlist por error.
        command += ["--no-playlist", "--playlist-items", "1"]
    if audio_only:
        command += ["-f", "ba/b"]
    else:
        command += ["-f", "bv*+ba/b", "--merge-output-format", "mkv"]
        if prefer_h264 or video_quality != "max":
            sort = []
            if prefer_h264:
                sort.append("vcodec:h264")
            sort.append(
                "res" if video_quality == "max" else f"res:{video_quality}"
            )
            if prefer_h264:
                sort.append("acodec:aac")
            command += ["-S", ",".join(sort)]
        if subtitles:
            command += [
                "--write-subs",
                "--write-auto-subs",
                "--sub-langs",
                subtitle_langs or DEFAULT_SUBTITLE_LANGS,
                "--embed-subs",
            ]
    if section_from or section_to:
        start = section_from or "0"
        end = section_to or "inf"
        command += ["--download-sections", f"*{start}-{end}"]
    if with_thumbnail:
        command += ["--write-thumbnail", "--convert-thumbnails", "jpg"]
        # Plantilla vacía: evita que yt-dlp deje suelta la miniatura de la
        # playlist (p. ej. "00 - <título playlist> [<id>].jpg") en destino.
        command += ["-o", "pl_thumbnail:"]
    template = (
        "%(playlist_index)02d - %(title)s [%(id)s].%(ext)s"
        if playlist
        else "%(title)s [%(id)s].%(ext)s"
    )
    command += ["-P", str(output_dir), "-o", template]
    command += [
        "--progress-template",
        "download:%(progress._percent_str)s|%(progress._speed_str)s|"
        "%(progress._eta_str)s|%(info.playlist_index)s|%(info.n_entries)s",
        "--no-simulate",
    ]
    command += ["--print", _TITLE_TEMPLATE]
    command += ["--print-to-file", _PRINT_TEMPLATE, str(path_file)]
    command += [*cookie_source.ytdlp_args(), url]
    return command


def parse_speed(text: str) -> float:
    """Convierte una velocidad de yt-dlp (p. ej. ``1.50MiB/s``) a bytes/s.

    Devuelve ``0.0`` para ``"N/A"`` o cadena vacía; lanza ``ValueError`` si no
    se reconoce la unidad.
    """
    value = text.strip()
    if not value or value in ("N/A", "Unknown"):
        return 0.0
    match = _SPEED_PATTERN.match(value)
    if match is None:
        raise ValueError(f"velocidad no reconocida: {text!r}")
    number, unit = match.groups()
    return float(number) * _SPEED_UNITS[unit]


def _parse_eta(text: str) -> float:
    """Convierte ``"00:30"`` o ``"01:02:03"`` a segundos.

    ``"N/A"``, vacío o un valor no numérico (``"Unknown"``) devuelven ``inf``,
    que la GUI muestra como ``--:--``.
    """
    value = text.strip()
    if not value or value == "N/A":
        return float("inf")
    seconds = 0.0
    try:
        for part in value.split(":"):
            seconds = seconds * 60.0 + float(part)
    except ValueError:
        return float("inf")
    return seconds


def _parse_index(text: str) -> int:
    """Índice o total de playlist: entero ≥ 1, o ``0`` si no lo es."""
    try:
        value = int(text.strip())
    except ValueError:
        return 0
    return value if value >= 1 else 0


def parse_progress_line(line: str) -> tuple[float, float, float, int, int] | None:
    """Interpreta una línea ``[download:]<pct>|<velocidad>|<eta>[|<idx>|<total>]``.

    yt-dlp quita el prefijo ``download:`` de la plantilla en su salida, así que
    se acepta con o sin él. Devuelve ``(fraction, speed, eta, index, total)`` o
    ``None`` si la línea no es de progreso, tiene otro número de campos o el
    porcentaje o la velocidad no se pueden interpretar. ``index`` y ``total``
    valen ``0`` si faltan, no son enteros o son menores que 1 (yt-dlp imprime
    ``NA``).
    """
    body = line[len("download:") :] if line.startswith("download:") else line
    fields = body.split("|")
    if len(fields) not in (3, 5):
        return None
    percent_text, speed_text, eta_text = (field.strip() for field in fields[:3])
    try:
        fraction = clamp_fraction(
            fraction_from_percent(float(percent_text.rstrip("%")))
        )
        speed = parse_speed(speed_text)
    except (ValueError, KeyError):
        return None
    eta = _parse_eta(eta_text)
    if len(fields) == 5:
        index = _parse_index(fields[3])
        total = _parse_index(fields[4])
    else:
        index = 0
        total = 0
    return fraction, speed, eta, index, total


def parse_info_lines(text: str) -> list[DownloadedItem]:
    """Convierte las líneas JSON que dejó yt-dlp en ``path_file`` en items.

    Una línea se ignora si no es JSON, no es un objeto o su ``filepath`` no es
    una cadena que apunte a un fichero existente. Se mantiene el orden y se
    descarta la ruta repetida (se queda con la primera).
    """
    items: list[DownloadedItem] = []
    seen: set[Path] = set()
    for line in text.splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        raw_path = payload.get("filepath")
        if not isinstance(raw_path, str):
            continue
        path = Path(raw_path)
        if not path.is_file() or path in seen:
            continue
        seen.add(path)
        thumbnail = path.with_suffix(".jpg")
        items.append(
            DownloadedItem(
                path=path,
                info=payload,
                thumbnail=thumbnail if thumbnail.is_file() else None,
            )
        )
    return items


def _read_path_file(path_file: Path) -> str:
    """Contenido UTF-8 de ``path_file``, o cadena vacía si no se puede leer."""
    try:
        return path_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _run(
    command: list[str],
    on_progress: ProgressCallback,
    *,
    playlist: bool,
    cancel: threading.Event | None = None,
    on_title: Callable[[str], None] | None = None,
) -> proc.ProcessResult:
    """Ejecuta yt-dlp y traduce cada línea de progreso a ``StageProgress``.

    La línea del título de cada elemento va a ``on_title``, si se da.
    """

    def handle_line(line: str) -> None:
        if line.startswith(TITLE_PREFIX):
            title = line[len(TITLE_PREFIX):].strip()
            if on_title is not None and title:
                on_title(title)
            return
        parsed = parse_progress_line(line)
        if parsed is None:
            return
        fraction, speed, eta, index, total = parsed
        if playlist and total > 1 and index >= 1:
            fraction = clamp_fraction(((index - 1) + fraction) / total)
            message = f"Elemento {index}/{total}"
        else:
            message = ""
        on_progress(
            StageProgress(
                fraction=fraction, speed=speed, eta=eta, message=message
            )
        )

    try:
        return proc.run_streaming(command, on_line=handle_line, cancel=cancel)
    except FileNotFoundError as exc:
        raise DownloadError(f"yt-dlp no encontrado: {exc}") from exc


def download(
    url: str,
    *,
    output_dir: Path,
    cookie_source: CookieSource,
    on_progress: ProgressCallback,
    audio_only: bool = False,
    playlist: bool = False,
    with_thumbnail: bool = False,
    prefer_h264: bool = False,
    video_quality: str = "max",
    subtitles: bool = False,
    subtitle_langs: str = DEFAULT_SUBTITLE_LANGS,
    section_from: str = "",
    section_to: str = "",
    on_error_retry: Callable[[], bool] | None = None,
    cancel: threading.Event | None = None,
    on_title: Callable[[str], None] | None = None,
    yt_dlp: str = "yt-dlp",
) -> list[DownloadedItem]:
    """Descarga ``url`` con yt-dlp y devuelve los ficheros finales.

    Reintenta una sola vez si yt-dlp falla y ``on_error_retry`` devuelve
    ``True``. Una descarga cancelada no se reintenta. En una playlist los
    fallos parciales se toleran si algún elemento terminó. Cualquier otro fallo
    se reporta como ``DownloadError``.
    """
    with tempfile.NamedTemporaryFile(
        prefix="joseante-path-", suffix=".txt", delete=False
    ) as handle:
        path_file = Path(handle.name)
    try:
        command = build_command(
            url,
            output_dir=output_dir,
            cookie_source=cookie_source,
            path_file=path_file,
            audio_only=audio_only,
            playlist=playlist,
            with_thumbnail=with_thumbnail,
            prefer_h264=prefer_h264,
            video_quality=video_quality,
            subtitles=subtitles,
            subtitle_langs=subtitle_langs,
            section_from=section_from,
            section_to=section_to,
            yt_dlp=yt_dlp,
        )
        result = _run(
            command, on_progress, playlist=playlist, cancel=cancel, on_title=on_title
        )
        cancelled = cancel is not None and cancel.is_set()
        if (
            result.returncode != 0
            and not cancelled
            and on_error_retry is not None
            and on_error_retry()
        ):
            # El fichero puede traer líneas del intento fallido; se descartan
            # antes de reintentar para no mezclar sus resultados.
            path_file.write_text("", encoding="utf-8")
            result = _run(
            command, on_progress, playlist=playlist, cancel=cancel, on_title=on_title
        )
        items = parse_info_lines(_read_path_file(path_file))
        if result.returncode != 0 and not (playlist and items):
            detail = result.stderr.strip()
            raise DownloadError(
                f"yt-dlp falló con código {result.returncode}: {detail}"
            )
        if not items:
            raise DownloadError("yt-dlp no informó de ningún fichero final")
    finally:
        path_file.unlink(missing_ok=True)
    on_progress(StageProgress(fraction=1.0))
    return items
