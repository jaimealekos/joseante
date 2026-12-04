"""Detección del codificador H.264 por hardware disponible en el equipo."""

import subprocess
import threading
from dataclasses import dataclass

TEST_SIZE = "256x256"
TEST_DURATION = "0.2"
DETECT_TIMEOUT = 20.0


@dataclass(frozen=True)
class Encoder:
    """Codificador H.264 por hardware con sus argumentos de calidad."""

    name: str              # "h264_nvenc" | "h264_qsv" | "h264_amf"
    label: str             # "NVIDIA NVENC" | "Intel Quick Sync" | "AMD AMF"
    args: tuple[str, ...]  # argumentos que siguen a "-c:v <name>"


CANDIDATES: tuple[Encoder, ...] = (
    Encoder("h264_nvenc", "NVIDIA NVENC", ("-preset", "p4", "-cq", "23")),
    Encoder(
        "h264_qsv",
        "Intel Quick Sync",
        ("-preset", "medium", "-global_quality", "23"),
    ),
    Encoder(
        "h264_amf",
        "AMD AMF",
        ("-quality", "quality", "-rc", "cqp", "-qp_i", "22", "-qp_p", "24"),
    ),
)

_lock = threading.Lock()
_resolved = False
_cached_encoder: Encoder | None = None


def _command(ffmpeg: str, encoder: Encoder) -> list[str]:
    """Orden que codifica un instante de negro con el codificador dado."""
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c=black:s={TEST_SIZE}:d={TEST_DURATION}",
        "-c:v",
        encoder.name,
        *encoder.args,
        "-f",
        "null",
        "-",
    ]


class FfmpegMissing(Exception):
    """No se pudo ejecutar ffmpeg con ningún candidato: aún no está instalado."""


def detect(*, ffmpeg: str = "ffmpeg", run=subprocess.run) -> Encoder | None:
    """Devuelve el primer codificador que funciona, o ``None`` si no hay ninguno.

    Un candidato que falla o se cuelga se descarta sin lanzar: se prueba el
    siguiente. Si ffmpeg no se pudo ejecutar con ninguno, lanza `FfmpegMissing`.
    """
    missing = 0
    for encoder in CANDIDATES:
        try:
            result = run(
                _command(ffmpeg, encoder),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=DETECT_TIMEOUT,
            )
        except OSError:
            missing += 1
            continue
        except subprocess.TimeoutExpired:
            continue
        if result.returncode == 0:
            return encoder
    if missing == len(CANDIDATES):
        raise FfmpegMissing(f"no se pudo ejecutar «{ffmpeg}»")
    return None


def cached(ffmpeg: str = "ffmpeg") -> Encoder | None:
    """Resultado de ``detect`` cacheado para todo el proceso.

    Sin ffmpeg ejecutable devuelve ``None`` sin cachear: se vuelve a probar
    cuando las herramientas ya estén instaladas.
    """
    global _resolved, _cached_encoder
    with _lock:
        if not _resolved:
            try:
                _cached_encoder = detect(ffmpeg=ffmpeg)
            except FfmpegMissing:
                return None
            _resolved = True
        return _cached_encoder
