"""Orquestación de cookies, descarga, conversión y borrado de intermedios."""

import os
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from . import album, converter, cookies, downloader, encoders
from .config import DEFAULT_SUBTITLE_LANGS
from .progress import StageProgress

DOWNLOAD_WEIGHT = 0.7
CONVERT_WEIGHT = 0.3


class JobError(Exception):
    """El trabajo completo no pudo completarse."""


@dataclass(frozen=True)
class JobRequest:
    """Petición inmutable de un trabajo completo."""

    url: str
    output_dir: Path            # carpeta destino única: ahí se descarga y queda el resultado
    cookie_source: cookies.CookieSource = field(
        default_factory=lambda: cookies.CookieSource("none", "")
    )
    audio_only: bool = False   # pestaña Audio
    playlist: bool = False     # alcance all/album
    album: bool = False        # alcance album (solo Audio)
    mp3_bitrate: str = "max"    # "max" o "320"/"256"/"192"/"160"/"128"
    audio_format: str = "mp3"  # "mp3" | "original"
    video_quality: str = "max"  # "max" o resolución numérica
    subtitles: bool = False
    subtitle_langs: str = DEFAULT_SUBTITLE_LANGS
    section_from: str = ""     # "m:ss" o "h:mm:ss"; vacío = desde el principio
    section_to: str = ""       # "m:ss" o "h:mm:ss"; vacío = hasta el final


@dataclass(frozen=True)
class JobProgress:
    """Instantánea del avance global del trabajo."""

    stage: str          # "download" | "convert" | "mp3" | "tag"
    fraction: float     # 0.0 .. 1.0 global
    elapsed: float      # segundos desde el inicio del trabajo
    eta: float          # segundos restantes de la etapa actual
    message: str        # p. ej. "Elemento 3/12"; "" en un solo elemento
    speed: float = 0.0  # bytes/s solo en "download"


JobProgressCallback = Callable[[JobProgress], None]


def unique_destination(path: Path) -> Path:
    """Primera ruta libre; si ya existe añade `` (n)`` antes del sufijo."""
    if not path.exists():
        return path
    index = 1
    while True:
        candidate = path.with_name(f"{path.stem} ({index}){path.suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def _source_kbps(item: downloader.DownloadedItem) -> float | None:
    """Bitrate de audio de YouTube (``abr``) si es un número positivo."""
    value = item.info.get("abr")
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value > 0:
        return value
    return None


def _ensure_not_cancelled(cancel: threading.Event | None) -> None:
    """Lanza ``JobError`` si la cancelación está activada."""
    if cancel is not None and cancel.is_set():
        raise JobError("cancelado")


def _download(
    request: JobRequest,
    source: cookies.CookieSource,
    on_progress: Callable[[StageProgress], None],
    on_retry_update: Callable[[], bool] | None,
    cancel: threading.Event | None,
    *,
    audio_only: bool,
    playlist: bool,
    with_thumbnail: bool,
    prefer_h264: bool,
    video_quality: str,
    subtitles: bool,
    subtitle_langs: str,
    section_from: str,
    section_to: str,
    on_title: Callable[[str], None] | None = None,
) -> list[downloader.DownloadedItem]:
    """Descarga con reintento único tras actualizar; fallo definitivo → JobError."""

    def attempt() -> list[downloader.DownloadedItem]:
        return downloader.download(
            request.url,
            output_dir=request.output_dir,
            cookie_source=source,
            on_progress=on_progress,
            audio_only=audio_only,
            playlist=playlist,
            with_thumbnail=with_thumbnail,
            prefer_h264=prefer_h264,
            video_quality=video_quality,
            subtitles=subtitles,
            subtitle_langs=subtitle_langs,
            section_from=section_from,
            section_to=section_to,
            cancel=cancel,
            on_title=on_title,
        )

    try:
        return attempt()
    except downloader.DownloadError as first:
        if on_retry_update is None or not on_retry_update():
            raise JobError(
                f"descarga fallida con cookies ({source.kind}): {first}"
            ) from first
        try:
            return attempt()
        except downloader.DownloadError as second:
            raise JobError(
                f"descarga fallida con cookies ({source.kind}): {second}"
            ) from second


def _convert_video(
    request: JobRequest,
    item: downloader.DownloadedItem,
    on_progress: Callable[[StageProgress], None],
    cancel: threading.Event | None,
    *,
    encoder: encoders.Encoder | None,
    on_notice: Callable[[str], None] | None,
) -> Path:
    """Convierte un vídeo a H.264 MP4 y borra el intermedio descargado.

    Sin codificador por hardware y con un vídeo que no es H.264 no falla: deja
    el fichero descargado tal cual y lo devuelve, avisando por ``on_notice``.
    """
    if encoder is None:
        try:
            info = converter.probe_video(item.path)
        except converter.ConversionError as exc:
            raise JobError(f"no se pudo inspeccionar el vídeo: {exc}") from exc
        if info.video_codec != "h264":
            codec = info.video_codec or "desconocido"
            if on_notice is not None:
                on_notice(
                    "Sin codificador H.264 por hardware: el vídeo queda en su "
                    f"formato original ({codec})."
                )
            return item.path
    try:
        converted = converter.convert(
            item.path,
            output_dir=request.output_dir,
            on_progress=on_progress,
            encoder=encoder,
            cancel=cancel,
        )
    except converter.ConversionError as exc:
        raise JobError(f"conversión fallida: {exc}") from exc
    if converted != item.path:
        item.path.unlink(missing_ok=True)
    return converted


def _convert_mp3(
    request: JobRequest,
    item: downloader.DownloadedItem,
    on_progress: Callable[[StageProgress], None],
    cancel: threading.Event | None,
) -> Path:
    """Convierte un audio suelto a MP3 etiquetado y elimina el intermedio."""
    tags = album.solo_tags_from_info(item.info)
    output = unique_destination(request.output_dir / (item.path.stem + ".mp3"))
    try:
        converter.convert_to_mp3(
            item.path,
            output_path=output,
            bitrate=request.mp3_bitrate,
            source_kbps=_source_kbps(item),
            tags=tags,
            cover=item.thumbnail,
            on_progress=on_progress,
            cancel=cancel,
        )
    except converter.ConversionError as exc:
        raise JobError(f"conversión fallida: {exc}") from exc
    item.path.unlink(missing_ok=True)
    if item.thumbnail is not None:
        item.thumbnail.unlink(missing_ok=True)
    return output


def _tag_original_audio(
    item: downloader.DownloadedItem,
    on_progress: Callable[[StageProgress], None],
    cancel: threading.Event | None,
) -> Path:
    """Etiqueta un audio suelto sin recodificar y conserva su contenedor."""
    tags = album.solo_tags_from_info(item.info)
    temporary = unique_destination(
        item.path.with_name(item.path.stem + ".etiquetado" + item.path.suffix)
    )
    try:
        converter.tag_audio(
            item.path,
            output_path=temporary,
            tags=tags,
            cover=item.thumbnail,
            on_progress=on_progress,
            cancel=cancel,
        )
    except converter.ConversionError as exc:
        raise JobError(f"etiquetado fallido: {exc}") from exc
    item.path.unlink(missing_ok=True)
    os.replace(temporary, item.path)
    if item.thumbnail is not None:
        item.thumbnail.unlink(missing_ok=True)
    return item.path


def _convert_album_track(
    request: JobRequest,
    album_dir: Path,
    item: downloader.DownloadedItem,
    tags: album.TrackTags,
    cover: Path | None,
    on_progress: Callable[[StageProgress], None],
    cancel: threading.Event | None,
) -> Path:
    """Convierte una pista de álbum a MP3 con etiquetas y portada comunes."""
    output = unique_destination(album_dir / album.track_filename(tags))
    try:
        converter.convert_to_mp3(
            item.path,
            output_path=output,
            bitrate=request.mp3_bitrate,
            source_kbps=_source_kbps(item),
            tags=tags,
            cover=cover,
            on_progress=on_progress,
            cancel=cancel,
        )
    except converter.ConversionError as exc:
        raise JobError(f"conversión fallida: {exc}") from exc
    item.path.unlink(missing_ok=True)
    return output


def _discard_album_items(items: list[downloader.DownloadedItem]) -> None:
    """Borra descargados y miniaturas de todos los items (álbum cancelado)."""
    for item in items:
        item.path.unlink(missing_ok=True)
        if item.thumbnail is not None:
            item.thumbnail.unlink(missing_ok=True)


def _album_directory(
    request: JobRequest,
    first_item: downloader.DownloadedItem,
    total: int,
    artist: str | None,
) -> Path:
    """Crea y devuelve la subcarpeta común del álbum a partir de la primera pista."""
    first_tags = album.tags_from_info(first_item.info, total=total, artist=artist)
    album_dir = request.output_dir / album.album_folder_name(first_tags)
    album_dir.mkdir(parents=True, exist_ok=True)
    return album_dir


def run_job(
    request: JobRequest,
    on_progress: JobProgressCallback,
    *,
    on_retry_update: Callable[[], bool] | None = None,
    on_choose_artist: Callable[[list[tuple[str, int]]], str | None] | None = None,
    cancel: threading.Event | None = None,
    on_title: Callable[[str], None] | None = None,
    on_notice: Callable[[str], None] | None = None,
) -> list[Path]:
    """Ejecuta el trabajo completo y devuelve las rutas finales en orden.

    ``on_title`` recibe el título de cada elemento en cuanto yt-dlp lo conoce.
    ``on_notice`` recibe los avisos que no interrumpen el trabajo.
    """
    started = time.monotonic()

    def report(
        stage: str, fraction: float, eta: float, message: str, speed: float = 0.0
    ) -> None:
        on_progress(
            JobProgress(
                stage=stage,
                fraction=fraction,
                elapsed=time.monotonic() - started,
                eta=eta,
                message=message,
                speed=speed,
            )
        )

    _ensure_not_cancelled(cancel)
    source = request.cookie_source
    _ensure_not_cancelled(cancel)

    audio_only = request.audio_only
    # El alcance «álbum» solo tiene sentido al convertir audio a MP3.
    album_mode = audio_only and request.album and request.audio_format == "mp3"
    playlist = request.playlist
    encoder = None if audio_only else encoders.cached()

    def handle_download(progress: StageProgress) -> None:
        report(
            "download",
            progress.fraction * DOWNLOAD_WEIGHT,
            progress.eta,
            progress.message,
            progress.speed,
        )

    def make_handler(
        stage: str, index: int, total: int
    ) -> Callable[[StageProgress], None]:
        def handle(progress: StageProgress) -> None:
            message = f"Elemento {index + 1}/{total}" if total > 1 else ""
            report(
                stage,
                DOWNLOAD_WEIGHT
                + ((index + progress.fraction) / total) * CONVERT_WEIGHT,
                progress.eta,
                message,
            )

        return handle

    items = _download(
        request,
        source,
        handle_download,
        on_retry_update,
        cancel,
        audio_only=audio_only,
        playlist=playlist,
        with_thumbnail=audio_only,
        prefer_h264=encoder is None,
        video_quality=request.video_quality,
        subtitles=request.subtitles,
        subtitle_langs=request.subtitle_langs,
        section_from=request.section_from,
        section_to=request.section_to,
        on_title=on_title,
    )
    _ensure_not_cancelled(cancel)

    total = len(items)
    cover = (
        next((item.thumbnail for item in items if item.thumbnail is not None), None)
        if album_mode
        else None
    )
    results: list[Path] = []
    if album_mode and items:
        # Artista común del álbum, antes de crear la carpeta y de convertir nada.
        candidates = album.artist_candidates(
            [album.tags_from_info(item.info, total=total) for item in items]
        )
        chosen: str | None
        if not candidates:
            chosen = None
        elif len(candidates) == 1:
            chosen = candidates[0][0]
        else:
            choice = (
                candidates[0][0]
                if on_choose_artist is None
                else on_choose_artist(candidates)
            )
            if choice is None or not choice.strip():
                _discard_album_items(items)
                raise JobError("cancelado")
            chosen = choice.strip()

        # Artista, año y álbum son comunes: la subcarpeta se nombra con la
        # primera pista y se reutiliza si ya existe.
        album_dir = _album_directory(request, items[0], total, chosen)
        for index, item in enumerate(items):
            _ensure_not_cancelled(cancel)
            tags = album.tags_from_info(item.info, total=total, artist=chosen)
            if tags.track == 0:
                tags = replace(tags, track=index + 1)
            results.append(
                _convert_album_track(
                    request,
                    album_dir,
                    item,
                    tags,
                    cover,
                    make_handler("mp3", index, total),
                    cancel,
                )
            )
    else:
        for index, item in enumerate(items):
            _ensure_not_cancelled(cancel)
            if not audio_only:
                result = _convert_video(
                    request,
                    item,
                    make_handler("convert", index, total),
                    cancel,
                    encoder=encoder,
                    on_notice=on_notice,
                )
            elif request.audio_format == "original":
                result = _tag_original_audio(
                    item, make_handler("tag", index, total), cancel
                )
            else:
                result = _convert_mp3(
                    request, item, make_handler("mp3", index, total), cancel
                )
            results.append(result)

    if album_mode:
        # La portada se usa hasta la última pista; las miniaturas se borran al final.
        for item in items:
            if item.thumbnail is not None:
                item.thumbnail.unlink(missing_ok=True)

    return results
