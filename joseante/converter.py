"""Transcodificación a H.264 MP4 con ffmpeg y parseo de su progreso."""

import json
import math
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import proc
from .album import TrackTags
from .encoders import Encoder
from .progress import ProgressCallback, StageProgress, clamp_fraction

AUDIO_BITRATE = "192k"
NO_ENCODER_MESSAGE = (
    "Este equipo no tiene codificador H.264 por hardware (NVIDIA, Intel o AMD) "
    "y el vídeo no viene en H.264."
)

MP3_STANDARD_KBPS = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
MP3_FALLBACK_KBPS = 320          # "max" sin bitrate de origen conocido
MP3_MAX_BITRATE = "max"          # valor de bitrate que significa "igualar el origen"
COVER_CROP = "crop='min(iw,ih)':'min(iw,ih)'"   # recorte cuadrado centrado de la portada
PREVIEW_SIZE = 220               # píxeles del PNG cuadrado de vista previa
_MP3_SUFFIX = ".mp3"
_FLAC_SUFFIX = ".flac"
# Contenedores de audio que se pueden etiquetar copiando el audio.
_TAGGABLE_SUFFIXES = (
    _MP3_SUFFIX,
    _FLAC_SUFFIX,
    ".m4a",
    ".m4b",
    ".mp4",
    ".opus",
    ".ogg",
    ".oga",
    ".webm",
    ".aac",
    ".wav",
)
# Contenedores que admiten una carátula adjunta como imagen.
_COVER_SUFFIXES = (".mp3", ".flac", ".m4a", ".m4b", ".mp4")


class ConversionError(Exception):
    """ffmpeg no pudo convertir o inspeccionar el fichero."""


@dataclass(frozen=True)
class VideoInfo:
    video_codec: str        # "h264", "vp9", "av1", ...
    audio_codec: str        # "" si no hay pista de audio
    duration: float         # segundos; inf si se desconoce


@dataclass(frozen=True)
class MediaInfo:
    """Ficha de un fichero terminado: medidas, duración y códecs."""

    width: int = 0          # 0 si no hay vídeo
    height: int = 0         # 0 si no hay vídeo
    duration: float = 0.0   # segundos; 0.0 si se desconoce
    video_codec: str = ""   # "h264", ...; "" sin vídeo
    audio_codec: str = ""   # "aac", "mp3", ...; "" sin audio


def _parse_duration(payload: dict) -> float:
    """Duración en segundos del primer campo válido, o ``inf`` si no hay."""
    candidates = []
    format_block = payload.get("format")
    if isinstance(format_block, dict):
        candidates.append(format_block.get("duration"))
    streams = payload.get("streams")
    if isinstance(streams, list):
        for stream in streams:
            if isinstance(stream, dict):
                candidates.append(stream.get("duration"))
    for raw in candidates:
        if raw is None:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return float("inf")


def _probe_payload(input_path: Path, *, ffprobe: str) -> dict:
    """Ejecuta ffprobe sobre ``input_path`` y devuelve su JSON ya parseado."""
    command = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(input_path),
    ]
    try:
        result = proc.run_streaming(command)
    except FileNotFoundError as exc:
        raise ConversionError(f"falta ffprobe: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip()
        raise ConversionError(
            f"ffprobe no pudo inspeccionar «{input_path}»: {detail}"
        )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ConversionError(
            f"ffprobe devolvió JSON ilegible para «{input_path}»: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise ConversionError(
            f"ffprobe devolvió JSON ilegible para «{input_path}»"
        )
    return payload


def probe_video(input_path: Path, *, ffprobe: str = "ffprobe") -> VideoInfo:
    """Inspecciona ``input_path`` con ffprobe y devuelve sus códecs y duración."""
    payload = _probe_payload(input_path, ffprobe=ffprobe)

    video_codec = ""
    audio_codec = ""
    streams = payload.get("streams")
    if isinstance(streams, list):
        for stream in streams:
            if not isinstance(stream, dict):
                continue
            codec_type = stream.get("codec_type")
            if codec_type == "video" and not video_codec:
                video_codec = str(stream.get("codec_name", ""))
            elif codec_type == "audio" and not audio_codec:
                audio_codec = str(stream.get("codec_name", ""))

    return VideoInfo(
        video_codec=video_codec,
        audio_codec=audio_codec,
        duration=_parse_duration(payload),
    )


def probe_media(input_path: Path, *, ffprobe: str = "ffprobe") -> MediaInfo:
    """Mide y lee los códecs de un fichero con ffprobe; falla con ``ConversionError``."""
    payload = _probe_payload(input_path, ffprobe=ffprobe)

    width = 0
    height = 0
    video_codec = ""
    audio_codec = ""
    streams = payload.get("streams")
    if isinstance(streams, list):
        for stream in streams:
            if not isinstance(stream, dict):
                continue
            codec_type = stream.get("codec_type")
            if codec_type == "video" and not video_codec:
                video_codec = str(stream.get("codec_name", ""))
                width = _positive_int(stream.get("width"))
                height = _positive_int(stream.get("height"))
            elif codec_type == "audio" and not audio_codec:
                audio_codec = str(stream.get("codec_name", ""))
    duration = _parse_duration(payload)

    return MediaInfo(
        width=width,
        height=height,
        duration=duration if math.isfinite(duration) else 0.0,
        video_codec=video_codec,
        audio_codec=audio_codec,
    )


def _positive_int(value: object) -> int:
    """Entero positivo de un campo de ffprobe; 0 si falta o no sirve."""
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def build_command(
    input_path: Path,
    output_path: Path,
    *,
    video_codec: str,
    audio_codec: str,
    encoder: Encoder | None,
    ffmpeg: str = "ffmpeg",
) -> list[str]:
    """Construye la orden de ffmpeg para remuxear o transcodificar a MP4."""
    # -map 0 conserva también los subtítulos que yt-dlp incrustó en el MKV.
    command = [ffmpeg, "-y", "-i", str(input_path), "-map", "0"]
    if video_codec == "h264":
        command += ["-c:v", "copy"]
    elif encoder is None:
        raise ConversionError(NO_ENCODER_MESSAGE)
    else:
        command += ["-c:v", encoder.name, *encoder.args]
    if audio_codec == "aac":
        command += ["-c:a", "copy"]
    else:
        command += ["-c:a", "aac", "-b:a", AUDIO_BITRATE]
    command += ["-c:s", "mov_text"]
    command += [
        "-movflags",
        "+faststart",
        "-progress",
        "pipe:1",
        "-nostats",
        str(output_path),
    ]
    return command


def parse_progress_line(line: str, duration: float) -> float | None:
    """Traduce ``out_time_ms=N`` a una fracción 0..1, o ``None`` si no aplica."""
    if not math.isfinite(duration) or duration <= 0:
        return None
    prefix = "out_time_ms="
    if not line.startswith(prefix):
        return None
    raw = line[len(prefix):].strip()
    try:
        value = int(raw)
    except ValueError:
        return None
    return clamp_fraction(value / (duration * 1e6))


def convert(
    input_path: Path,
    *,
    output_dir: Path,
    on_progress: ProgressCallback,
    encoder: Encoder | None,
    cancel: threading.Event | None = None,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
) -> Path:
    """Convierte ``input_path`` a MP4 y devuelve la ruta del fichero final.

    Si ya es un MP4 H.264 con audio AAC (o sin audio) no ejecuta ffmpeg. Si la
    salida coincide con la entrada escribe primero en ``<stem>.tmp.mp4`` y la
    reemplaza al terminar.
    """
    info = probe_video(input_path, ffprobe=ffprobe)
    if (
        input_path.suffix.lower() == ".mp4"
        and info.video_codec == "h264"
        and info.audio_codec in ("aac", "")
    ):
        return input_path

    output_path = output_dir / (input_path.stem + ".mp4")
    if output_path == input_path:
        working_path = output_path.with_name(output_path.stem + ".tmp.mp4")
    else:
        working_path = output_path

    command = build_command(
        input_path,
        working_path,
        video_codec=info.video_codec,
        audio_codec=info.audio_codec,
        encoder=encoder,
        ffmpeg=ffmpeg,
    )

    def handle_line(line: str) -> None:
        fraction = parse_progress_line(line, info.duration)
        if fraction is not None:
            on_progress(StageProgress(fraction=fraction))

    success = False
    try:
        try:
            result = proc.run_streaming(command, on_line=handle_line, cancel=cancel)
        except FileNotFoundError as exc:
            raise ConversionError(f"falta ffmpeg: {exc}") from exc

        if result.returncode != 0:
            detail = result.stderr.strip()
            hint = (
                f" Comprueba que el codificador {encoder.label} funcione "
                "(controladores de la tarjeta gráfica al día)."
                if encoder is not None
                else ""
            )
            raise ConversionError(
                f"ffmpeg falló con código {result.returncode}: {detail}.{hint}"
            )

        if working_path != output_path:
            if not working_path.is_file():
                raise ConversionError(
                    f"ffmpeg no generó el fichero final «{output_path}»"
                )
            os.replace(working_path, output_path)
        elif not output_path.is_file():
            raise ConversionError(
                f"ffmpeg no generó el fichero final «{output_path}»"
            )
        success = True
    finally:
        # Ante cualquier fallo se descarta la salida parcial; nunca el input.
        if not success:
            working_path.unlink(missing_ok=True)

    on_progress(StageProgress(fraction=1.0))
    return output_path


def _bitrate_to_int(raw: object) -> int | None:
    """Convierte un ``bit_rate`` de ffprobe en entero positivo, o ``None``."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def probe_audio_bitrate(
    input_path: Path, *, ffprobe: str = "ffprobe"
) -> int | None:
    """Bitrate de audio en kbps del primer stream con dato, o del formato."""
    payload = _probe_payload(input_path, ffprobe=ffprobe)

    streams = payload.get("streams")
    if isinstance(streams, list):
        for stream in streams:
            if not isinstance(stream, dict):
                continue
            if stream.get("codec_type") != "audio":
                continue
            value = _bitrate_to_int(stream.get("bit_rate"))
            if value is not None:
                return round(value / 1000)

    format_block = payload.get("format")
    if isinstance(format_block, dict):
        value = _bitrate_to_int(format_block.get("bit_rate"))
        if value is not None:
            return round(value / 1000)
    return None


def choose_mp3_bitrate(requested: str, source_kbps: float | None) -> int:
    """Traduce el bitrate pedido a un valor estándar de MP3 en kbps."""
    if requested == MP3_MAX_BITRATE:
        if source_kbps is None or source_kbps <= 0:
            return MP3_FALLBACK_KBPS
        for option in MP3_STANDARD_KBPS:
            if option >= source_kbps:
                return option
        return MP3_STANDARD_KBPS[-1]

    try:
        value = int(requested)
    except (TypeError, ValueError):
        raise ValueError(requested) from None
    if value not in MP3_STANDARD_KBPS:
        raise ValueError(requested)
    return value


def build_mp3_command(
    input_path: Path,
    output_path: Path,
    *,
    bitrate_kbps: int | None,
    tags: TrackTags | None = None,
    cover: Path | None = None,
    ffmpeg: str = "ffmpeg",
) -> list[str]:
    """Construye la orden de ffmpeg para convertir a MP3 con etiquetas ID3.

    ``bitrate_kbps=None`` copia el audio tal cual (el origen ya está en MP3).
    """
    command = [ffmpeg, "-y", "-i", str(input_path)]
    if cover is not None:
        command += ["-i", str(cover)]
    command += ["-map", "0:a:0"]
    command += _cover_args(cover)
    if bitrate_kbps is None:
        command += ["-c:a", "copy"]
    else:
        command += ["-c:a", "libmp3lame", "-b:a", f"{bitrate_kbps}k"]
    command += ["-id3v2_version", "3"]
    if tags is not None:
        command += _common_metadata_args(tags) + _id3_track_args(tags)
    command += ["-progress", "pipe:1", "-nostats", str(output_path)]
    return command


def build_tag_command(
    input_path: Path,
    output_path: Path,
    *,
    tags: TrackTags,
    cover: Path | None,
    ffmpeg: str,
) -> list[str]:
    """Construye la orden que copia el audio y deja solo las etiquetas de `tags`.

    La extensión de `output_path` decide las etiquetas (ID3 para MP3, Vorbis
    para FLAC y metadatos genéricos para M4A, Opus, WebM…). Una extensión no
    admitida lanza ``ConversionError``. La carátula solo se adjunta en los
    contenedores que la soportan.
    """
    suffix = output_path.suffix.lower()
    if suffix not in _TAGGABLE_SUFFIXES:
        allowed = ", ".join(_TAGGABLE_SUFFIXES)
        raise ConversionError(
            f"extensión de salida no admitida en «{output_path}»: "
            f"usa una de {allowed}"
        )

    with_cover = cover is not None and suffix in _COVER_SUFFIXES
    command = [ffmpeg, "-y", "-i", str(input_path)]
    if with_cover:
        command += ["-i", str(cover)]
    command += ["-map_metadata", "-1", "-map", "0:a:0"]
    command += _cover_args(cover if with_cover else None)
    command += ["-c:a", "copy"]
    command += _common_metadata_args(tags)
    if suffix == _MP3_SUFFIX:
        command += ["-id3v2_version", "3"] + _id3_track_args(tags)
    elif suffix == _FLAC_SUFFIX:
        command += _flac_track_args(tags)
    else:
        command += _generic_track_args(tags)
    if suffix in (".m4a", ".m4b", ".mp4"):
        command += ["-movflags", "+faststart"]
    command += ["-progress", "pipe:1", "-nostats", str(output_path)]
    return command


def _cover_args(cover: Path | None) -> list[str]:
    """Argumentos de la portada adjunta, o ``-vn`` si no hay portada."""
    if cover is None:
        return ["-vn"]
    return [
        "-map",
        "1:v:0",
        "-c:v",
        "mjpeg",
        "-vf",
        COVER_CROP,
        "-disposition:v:0",
        "attached_pic",
        "-metadata:s:v",
        "title=Album cover",
        "-metadata:s:v",
        "comment=Cover (front)",
    ]


def _common_metadata_args(tags: TrackTags) -> list[str]:
    """Etiquetas comunes a MP3 y FLAC; el número de pista va aparte."""
    args = [
        "-metadata",
        f"artist={tags.artist}",
        "-metadata",
        f"album_artist={tags.album_artist or tags.artist}",
        "-metadata",
        f"title={tags.title}",
    ]
    if tags.album:
        args += ["-metadata", f"album={tags.album}"]
    if tags.year:
        args += ["-metadata", f"date={tags.year}"]
    return args


def _id3_track_args(tags: TrackTags) -> list[str]:
    """Número de pista de ID3: ``N/M``, o ``N`` si no se conoce el total."""
    if tags.total > 0:
        return ["-metadata", f"track={tags.track}/{tags.total}"]
    if tags.track > 0:
        return ["-metadata", f"track={tags.track}"]
    return []


def _flac_track_args(tags: TrackTags) -> list[str]:
    """Número de pista de FLAC: ``track=N`` y ``TRACKTOTAL=M`` por separado."""
    args: list[str] = []
    if tags.track > 0:
        args += ["-metadata", f"track={tags.track}"]
    if tags.total > 0:
        args += ["-metadata", f"TRACKTOTAL={tags.total}"]
    return args


def _generic_track_args(tags: TrackTags) -> list[str]:
    """Número de pista en contenedores que no son MP3 ni FLAC."""
    args: list[str] = []
    if tags.track > 0:
        args += ["-metadata", f"track={tags.track}"]
    if tags.total > 0:
        args += ["-metadata", f"tracktotal={tags.total}"]
    return args


def _run_ffmpeg(
    command: list[str],
    output_path: Path,
    *,
    on_line: Callable[[str], None] | None = None,
    cancel: threading.Event | None = None,
) -> None:
    """Ejecuta ffmpeg exigiendo el fichero final; ante fallo borra la salida.

    Nunca toca la entrada. Lanza ``ConversionError`` si falta el binario, si el
    código de salida no es 0 o si no se generó ``output_path``.
    """
    success = False
    try:
        try:
            result = proc.run_streaming(command, on_line=on_line, cancel=cancel)
        except FileNotFoundError as exc:
            raise ConversionError(f"falta ffmpeg: {exc}") from exc

        if result.returncode != 0:
            detail = result.stderr.strip()
            raise ConversionError(
                f"ffmpeg falló con código {result.returncode}: {detail}"
            )

        if not output_path.is_file():
            raise ConversionError(
                f"ffmpeg no generó el fichero final «{output_path}»"
            )
        success = True
    finally:
        # Ante cualquier fallo se descarta la salida parcial; nunca el input.
        if not success:
            output_path.unlink(missing_ok=True)


def convert_to_mp3(
    input_path: Path,
    *,
    output_path: Path,
    bitrate: str,
    on_progress: ProgressCallback,
    source_kbps: float | None = None,
    tags: TrackTags | None = None,
    cover: Path | None = None,
    cancel: threading.Event | None = None,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
) -> Path:
    """Convierte ``input_path`` a MP3 en ``output_path`` y devuelve esa ruta.

    Nunca borra la entrada. Ante cualquier fallo descarta la salida parcial.
    """
    info = probe_video(input_path, ffprobe=ffprobe)
    if source_kbps is None and bitrate == MP3_MAX_BITRATE:
        source_kbps = probe_audio_bitrate(input_path, ffprobe=ffprobe)
    try:
        kbps = choose_mp3_bitrate(bitrate, source_kbps)
    except ValueError as exc:
        raise ConversionError(f"bitrate MP3 no válido: {exc}") from exc

    command = build_mp3_command(
        input_path,
        output_path,
        bitrate_kbps=kbps,
        tags=tags,
        cover=cover,
        ffmpeg=ffmpeg,
    )

    def handle_line(line: str) -> None:
        fraction = parse_progress_line(line, info.duration)
        if fraction is not None:
            on_progress(StageProgress(fraction=fraction))

    _run_ffmpeg(command, output_path, on_line=handle_line, cancel=cancel)

    on_progress(StageProgress(fraction=1.0))
    return output_path


def tag_mp3(
    input_path: Path,
    *,
    output_path: Path,
    tags: TrackTags,
    cover: Path | None = None,
    on_progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
    ffmpeg: str = "ffmpeg",
) -> Path:
    """Copia un MP3 ya codificado añadiendo etiquetas ID3 y portada.

    No recodifica el audio (``bitrate_kbps=None``). Nunca borra la entrada; ante
    cualquier fallo descarta la salida parcial. Si falla el sondeo de duración,
    el progreso se limita al aviso final.
    """
    _require_distinct_output(input_path, output_path)
    command = build_mp3_command(
        input_path,
        output_path,
        bitrate_kbps=None,
        tags=tags,
        cover=cover,
        ffmpeg=ffmpeg,
    )
    _run_tag_command(command, input_path, output_path, on_progress, cancel)
    return output_path


def tag_audio(
    input_path: Path,
    *,
    output_path: Path,
    tags: TrackTags,
    cover: Path | None = None,
    on_progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
    ffmpeg: str = "ffmpeg",
) -> Path:
    """Copia el audio sin recodificar, sustituyendo etiquetas y portada.

    Admite los contenedores de `_TAGGABLE_SUFFIXES` (MP3, FLAC, M4A, Opus,
    WebM…). La carátula solo se adjunta en los que soportan imagen incrustada
    (`_COVER_SUFFIXES`); en el resto se copian solo las etiquetas. Quita las
    etiquetas que traiga. Nunca borra la entrada; ante cualquier fallo descarta
    la salida parcial. Si falla el sondeo de duración, el progreso se limita al
    aviso final.
    """
    _require_distinct_output(input_path, output_path)
    command = build_tag_command(
        input_path, output_path, tags=tags, cover=cover, ffmpeg=ffmpeg
    )
    _run_tag_command(command, input_path, output_path, on_progress, cancel)
    return output_path


def _require_distinct_output(input_path: Path, output_path: Path) -> None:
    """Rechaza una salida que pisaría la entrada."""
    if output_path == input_path:
        raise ConversionError(
            f"la salida no puede ser la entrada «{input_path}»"
        )


def _run_tag_command(
    command: list[str],
    input_path: Path,
    output_path: Path,
    on_progress: ProgressCallback | None,
    cancel: threading.Event | None,
) -> None:
    """Ejecuta una orden de etiquetado informando del progreso si se pidió."""
    try:
        duration = probe_video(input_path).duration
    except ConversionError:
        duration = float("inf")

    def handle_line(line: str) -> None:
        fraction = parse_progress_line(line, duration)
        if fraction is not None:
            on_progress(StageProgress(fraction=fraction))

    _run_ffmpeg(
        command,
        output_path,
        on_line=handle_line if on_progress is not None else None,
        cancel=cancel,
    )

    if on_progress is not None:
        on_progress(StageProgress(fraction=1.0))


def make_cover_preview(
    cover: Path,
    dest_png: Path,
    *,
    size: int = PREVIEW_SIZE,
    ffmpeg: str = "ffmpeg",
) -> Path:
    """Genera un PNG cuadrado de ``size`` px con la portada recortada."""
    command = [
        ffmpeg,
        "-y",
        "-i",
        str(cover),
        "-vf",
        f"{COVER_CROP},scale={size}:{size}",
        "-frames:v",
        "1",
        str(dest_png),
    ]
    try:
        result = proc.run_streaming(command)
    except FileNotFoundError as exc:
        raise ConversionError(
            f"No se pudo preparar la vista previa de la portada: falta ffmpeg: {exc}"
        ) from exc

    if result.returncode != 0 or not dest_png.is_file():
        detail = result.stderr.strip() or "ffmpeg no generó el PNG"
        raise ConversionError(
            f"No se pudo preparar la vista previa de la portada: {detail}"
        )
    return dest_png
