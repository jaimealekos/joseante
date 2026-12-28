"""Estado estructurado de las pistas y las fuentes de un trabajo de música.

Tipos puros, sin dependencias del proyecto: la vista recibe estas filas y actualiza
una tabla en su sitio, sin tener que interpretar líneas de texto.
"""

from dataclasses import dataclass
from typing import Callable

PHASE_PENDING = "pendiente"        # aún no se ha buscado ni bajado
PHASE_SEARCHING = "buscando"
PHASE_FOUND = "encontrada"         # hay candidato seguro, sin empezar a bajar
PHASE_CONNECTING = "conectando"    # Soulseek: pedida al usuario, sin respuesta
PHASE_QUEUED = "en-cola"           # Soulseek: en la cola remota del usuario
PHASE_DOWNLOADING = "bajando"
PHASE_CONVERTING = "convirtiendo"  # ffmpeg a MP3
PHASE_TAGGING = "etiquetando"
PHASE_DONE = "lista"
PHASE_FAILED = "fallida"
PHASE_REVIEW = "dudosa"            # queda para el diálogo Revisar pistas
PHASE_SKIPPED = "saltada"
PHASE_CANCELLED = "cancelada"     # el trabajo se canceló antes de acabarla


@dataclass(frozen=True)
class TrackUpdate:
    """Estado de una fila de la tabla de pistas."""

    index: int                # posición en el lanzamiento, desde 0; clave de la fila
    number: int
    title: str
    artist: str
    phase: str
    source: str = ""          # id de trackmatch.SOURCE_*; "" si aún no hay fuente
    url: str = ""             # página web del candidato en curso; "" con Soulseek o sin candidato
    user: str = ""            # Soulseek: usuario que la sirve
    ext: str = ""             # ".flac", ".mp3"
    bitrate: int = 0          # kbps; 0 si no se conoce
    fraction: float = 0.0     # avance de la fase en 0..1
    bytes: int = 0
    total: int = 0            # 0 si no se conoce
    speed: float = 0.0        # bytes/s
    place: int = -1           # puesto en la cola del usuario; -1 si no lo ha dicho
    waited: float = 0.0       # segundos sin recibir datos con este candidato
    wait_limit: float = 0.0   # segundos tras los que se prueba el siguiente; 0 sin límite
    attempt: int = 1          # candidato en curso, desde 1
    attempts: int = 1         # candidatos seguros disponibles
    error: str = ""           # motivo, solo con PHASE_FAILED o PHASE_REVIEW
    path: str = ""            # ruta absoluta del fichero final; solo con PHASE_DONE


SOURCE_TRYING = "probando"
SOURCE_DONE = "terminada"
SOURCE_DISABLED = "desactivada"


@dataclass(frozen=True)
class SourceUpdate:
    """Estado de una fuente de búsqueda."""

    source: str               # id de trackmatch.SOURCE_*
    state: str
    pending: int              # pistas aún sin coincidencia segura al emitirlo
    found: int                # pistas que esta fuente resolvió con coincidencia segura
    reason: str = ""          # con SOURCE_DISABLED: por qué (cuenta rechazada, expulsado...)


TrackCallback = Callable[[TrackUpdate], None]
SourceCallback = Callable[[SourceUpdate], None]
