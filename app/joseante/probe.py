"""Sondeo de un enlace con yt-dlp: qué web es, si es lista y cuántos elementos.

No descarga: pide el JSON con ``-J --flat-playlist`` y traduce lo justo para
que el controller decida el alcance y la vista pinte la línea de detección.
"""

import json
import threading
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from . import proc
from .cookies import CookieSource

SITE_NAMES = {
    "youtube": "YouTube",
    "twitter": "X",
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "facebook": "Facebook",
    "reddit": "Reddit",
    "bluesky": "Bluesky",
    "vimeo": "Vimeo",
    "twitch": "Twitch",
    "dailymotion": "Dailymotion",
    "rtve": "RTVE",
    "soundcloud": "SoundCloud",
}
POST_EXTRACTORS = frozenset(
    {
        "twitter",
        "instagram",
        "bluesky",
        "reddit",
        "tiktok",
        "facebook",
        "threads",
        "tumblr",
    }
)
LIST_KIND_PLAYLIST = "playlist"
LIST_KIND_POST = "post"
PROBE_TIMEOUT = 30.0  # segundos máximos de yt-dlp para analizar un enlace


class ProbeError(Exception):
    """yt-dlp no pudo analizar el enlace o devolvió algo ilegible."""


@dataclass(frozen=True)
class LinkInfo:
    """Lo que se sabe de un enlace antes de descargarlo."""

    site: str
    title: str
    count: int
    is_list: bool
    list_kind: str
    has_list_param: bool


def _extractor_key(payload: dict) -> str:
    """Extractor en minúsculas y sin el sufijo tras ``:``."""
    raw = payload.get("extractor_key") or payload.get("extractor") or ""
    if not isinstance(raw, str):
        return ""
    return raw.split(":", 1)[0].strip().lower()


def _site_name(key: str) -> str:
    """Nombre legible del extractor; si no está en la tabla, capitalizado."""
    for known, name in SITE_NAMES.items():
        if key.startswith(known):  # "youtubetab", "twitterspaces"…
            return name
    return key[:1].upper() + key[1:]


def _has_list_param(url: str) -> bool:
    """¿La URL lleva ``list=`` en la consulta?"""
    try:
        query = urlsplit(url).query
    except ValueError:
        return False
    return "list" in parse_qs(query, keep_blank_values=True)


def _last_stderr_line(result: proc.ProcessResult, fallback: str) -> str:
    """Última línea no vacía de stderr, o `fallback`."""
    lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
    return lines[-1] if lines else fallback


def _parse(url: str, stdout: str) -> LinkInfo:
    """Convierte el JSON de yt-dlp en `LinkInfo`."""
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ProbeError(f"yt-dlp devolvió un JSON ilegible: {exc}") from exc
    if not isinstance(payload, dict):
        raise ProbeError("yt-dlp devolvió un JSON que no es un objeto")

    key = _extractor_key(payload)
    is_list = payload.get("_type") == "playlist"
    entries = payload.get("entries")
    if is_list:
        count = len(entries) if isinstance(entries, list) else 0
    else:
        count = 1
    title = payload.get("title")
    return LinkInfo(
        site=_site_name(key),
        title=title if isinstance(title, str) else "",
        count=count,
        is_list=is_list,
        list_kind=LIST_KIND_POST if key in POST_EXTRACTORS else LIST_KIND_PLAYLIST,
        has_list_param=_has_list_param(url) and not is_list,
    )


def probe(
    url: str,
    *,
    cookie_source: CookieSource,
    yt_dlp: str = "yt-dlp",
    cancel: threading.Event | None = None,
    timeout: float = PROBE_TIMEOUT,
    run=proc.run_streaming,
) -> LinkInfo:
    """Sondea ``url`` con yt-dlp y devuelve su `LinkInfo`.

    Lanza ``ProbeError`` si yt-dlp falla, se cancela o devuelve algo ilegible.
    """
    command = [
        yt_dlp,
        "-J",
        "--flat-playlist",
        "--no-playlist",
        "--no-warnings",
        "--encoding",
        "utf-8",
        "--remote-components",
        "ejs:github",
        *cookie_source.ytdlp_args(),
        url,
    ]
    try:
        result = run(command, cancel=cancel, timeout=timeout)
    except FileNotFoundError as exc:
        raise ProbeError(f"yt-dlp no encontrado: {exc}") from exc
    except proc.ProcessTimeoutError:
        raise ProbeError(f"yt-dlp no respondió en {timeout:g} s") from None

    if cancel is not None and cancel.is_set():
        raise ProbeError("cancelado")
    if result.returncode != 0:
        detail = _last_stderr_line(
            result, f"código de salida {result.returncode}"
        )
        raise ProbeError(f"yt-dlp falló: {detail}")
    return _parse(url, result.stdout)
