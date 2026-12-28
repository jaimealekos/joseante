"""Espera de las descargas de Soulseek, sin red ni tiempo real.

Solo queda el temporizador que mide cuánto lleva una descarga sin recibir bytes;
el sondeo y la espera adaptable viven ahora en `music_job` y en los carriles.
"""

import time
from typing import Callable

from .trackmatch import Candidate

POLL_SECONDS = 0.25  # cada cuánto se mira el estado de una descarga


class StallTimer:
    """Detecta una descarga que lleva demasiado tiempo sin recibir bytes."""

    def __init__(
        self, wait_seconds: float, clock: Callable[[], float] | None = None
    ) -> None:
        self._wait_seconds = wait_seconds
        self._clock = clock if clock is not None else time.monotonic
        self._bytes = 0
        self._changed_at = self._clock()

    def stalled(self, received: int) -> bool:
        """Anota los bytes recibidos; ¿lleva la espera entera sin que aumenten?"""
        now = self._clock()
        if received > self._bytes:
            self._bytes = received
            self._changed_at = now
        return now - self._changed_at >= self._wait_seconds

    def waited(self) -> float:
        """Segundos que lleva sin recibir bytes."""
        return self._clock() - self._changed_at


def stall_message(candidate: Candidate, wait_seconds: float) -> str:
    """Texto del fallo de una descarga atascada."""
    return f"{candidate.user} no envió datos en {wait_seconds} s"
