"""Traduce el error de yt-dlp a un estado corto y qué puede hacer el usuario."""

import re
from dataclasses import dataclass

from .cookies import login_required

DRM_PATTERN = re.compile(r"\bdrm\b")


@dataclass(frozen=True)
class Advice:
    """Estado del fallo, la frase que dice qué hacer y la acción ofrecida."""

    text: str    # estado corto: «ya no existe»
    hint: str    # qué hacer, una frase
    action: str  # "login" | "update" | "retry" | ""


_MEMBER_PHRASES = (
    "members-only",
    "join this channel",
    "available to this channel's members",
)
_GONE_PHRASES = (
    "video unavailable",
    "video is unavailable",  # yt-dlp: «This video is unavailable»
    "has been removed",
    "no longer available",
    "account associated with this video has been terminated",
    "this video does not exist",
)
_COUNTRY_PHRASES = (
    "not available in your country",
    "geo restrict",
    "blocked it in your country",
)
_UPCOMING_PHRASES = (
    "premieres in",
    "live event will begin",
    "is upcoming",
    "this live event",
)
_NOT_FOUND_PHRASES = ("http error 404", "http error 410")
_RATE_LIMIT_PHRASES = ("http error 429", "too many requests")
_FORMAT_PHRASES = (
    "requested format is not available",
    "unable to extract",
    "nsig extraction failed",
    "signature extraction failed",
    "failed to extract",
)
_NETWORK_PHRASES = (
    "timed out",
    "getaddrinfo failed",
    "network is unreachable",
    "connection reset",
    "connection refused",
    "unable to download webpage",
)
_DISK_PHRASES = ("no space left", "errno 28")
_PERMISSION_PHRASES = ("permission denied", "errno 13")


def _contains(text: str, phrases: tuple[str, ...]) -> bool:
    return any(phrase in text for phrase in phrases)


def explain(message: str) -> Advice:
    """Primera regla que case gana; el resto del mensaje no cambia la respuesta."""
    text = message.lower()
    if login_required(message):
        return Advice(
            "pide iniciar sesión",
            "Inicia sesión en la web con el botón; después se reintenta solo.",
            "login",
        )
    if _contains(text, _MEMBER_PHRASES):
        return Advice(
            "solo para miembros",
            "Inicia sesión con una cuenta que sea miembro del canal.",
            "login",
        )
    if _contains(text, _GONE_PHRASES):
        return Advice(
            "ya no existe",
            "El vídeo se borró o se hizo privado; no se puede bajar.",
            "",
        )
    if _contains(text, _COUNTRY_PHRASES):
        return Advice(
            "bloqueado en tu país",
            "El autor no lo permite en tu país.",
            "",
        )
    if _contains(text, _UPCOMING_PHRASES):
        return Advice(
            "aún no ha empezado",
            "Es un estreno o un directo programado; vuelve a pegarlo cuando empiece.",
            "",
        )
    if DRM_PATTERN.search(text):
        return Advice(
            "protegido con DRM",
            "Está cifrado; no se puede bajar.",
            "",
        )
    if _contains(text, _RATE_LIMIT_PHRASES):
        return Advice(
            "demasiadas peticiones",
            "La web está frenando las descargas; espera unos minutos y reintenta.",
            "retry",
        )
    # Antes que la red: un 404 también trae «unable to download webpage».
    if _contains(text, _NOT_FOUND_PHRASES):
        return Advice(
            "no se encuentra",
            "La página no existe o se ha movido; comprueba el enlace.",
            "",
        )
    if "unsupported url" in text:
        return Advice(
            "web no compatible",
            "yt-dlp no sabe bajar de esta web.",
            "",
        )
    if _contains(text, _FORMAT_PHRASES):
        return Advice(
            "la web ha cambiado",
            "Actualiza yt-dlp y se reintenta solo.",
            "update",
        )
    if _contains(text, _NETWORK_PHRASES):
        return Advice(
            "sin conexión",
            "Comprueba la conexión a internet y reintenta.",
            "retry",
        )
    if _contains(text, _DISK_PHRASES):
        return Advice(
            "disco lleno",
            "Libera espacio o elige otra carpeta destino.",
            "",
        )
    if _contains(text, _PERMISSION_PHRASES):
        return Advice(
            "sin permiso en la carpeta",
            "Elige otra carpeta destino.",
            "",
        )
    return Advice("error", "", "")
