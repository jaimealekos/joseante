"""Tipos de progreso compartidos por las etapas de descarga y conversión."""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class StageProgress:
    """Instantánea inmutable del avance de una etapa."""

    fraction: float
    speed: float = 0.0
    eta: float = float("inf")
    message: str = ""


ProgressCallback = Callable[[StageProgress], None]


def fraction_from_percent(percent: float) -> float:
    """Convierte un porcentaje 0..100 en una fracción 0.0..1.0."""
    return percent / 100.0


def clamp_fraction(value: float) -> float:
    """Recorta un valor al rango [0.0, 1.0]."""
    return max(0.0, min(1.0, value))
