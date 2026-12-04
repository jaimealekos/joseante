"""Sesiones propias de joseante y cookies de Firefox para yt-dlp.

joseante tiene su propio perfil de WebView2 (`navegador`), así que el usuario
inicia sesión una vez en una ventana de joseante y las cookies se leen de ese
perfil antes de cada descarga. Como alternativa, si hay un Firefox instalado,
yt-dlp puede usar directamente su sesión (`--cookies-from-browser firefox`).
"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Literal

_NETSCAPE_HEADER = "# Netscape HTTP Cookie File"
_FIREFOX_PROFILES = Path("Mozilla") / "Firefox" / "profiles.ini"


class CookieError(Exception):
    """No se pudo preparar el origen de cookies para yt-dlp."""


@dataclass(frozen=True)
class CookieRecord:
    """Una cookie en claro procedente del perfil de joseante."""

    domain: str
    path: str
    secure: bool
    expires: int  # epoch UTC; 0 = cookie de sesión
    name: str
    value: str
    http_only: bool = False


@dataclass(frozen=True)
class CookieSource:
    """Origen de las cookies para yt-dlp: fichero, Firefox o ninguno."""

    kind: Literal["file", "browser", "none"]
    value: str  # ruta al cookies.txt si kind=="file"; "" en el resto

    def ytdlp_args(self) -> list[str]:
        """Argumentos de yt-dlp que aportan estas cookies."""
        if self.kind == "file":
            return ["--cookies", self.value]
        if self.kind == "browser":
            return ["--cookies-from-browser", "firefox"]
        return []


@dataclass(frozen=True)
class Site:
    """Un sitio con inicio de sesión conocido."""

    key: str
    label: str
    hosts: tuple[str, ...]
    login_url: str
    cookie_urls: tuple[str, ...]
    session_cookies: tuple[str, ...]  # nombres que solo existen con sesión


SITES: tuple[Site, ...] = (
    Site(
        key="youtube",
        label="YouTube",
        hosts=("youtube.com", "youtu.be"),
        login_url=(
            "https://accounts.google.com/ServiceLogin?service=youtube"
            "&continue=https%3A%2F%2Fwww.youtube.com%2F"
        ),
        cookie_urls=("https://www.youtube.com",),
        session_cookies=("SID", "__Secure-3PSID"),
    ),
    Site(
        key="x",
        label="X",
        hosts=("x.com", "twitter.com"),
        login_url="https://x.com/i/flow/login",
        cookie_urls=("https://x.com",),
        session_cookies=("auth_token",),
    ),
    Site(
        key="instagram",
        label="Instagram",
        hosts=("instagram.com",),
        login_url="https://www.instagram.com/accounts/login/",
        cookie_urls=("https://www.instagram.com",),
        session_cookies=("sessionid",),
    ),
    Site(
        key="tiktok",
        label="TikTok",
        hosts=("tiktok.com",),
        login_url="https://www.tiktok.com/login",
        cookie_urls=("https://www.tiktok.com",),
        session_cookies=("sessionid",),
    ),
    Site(
        key="facebook",
        label="Facebook",
        hosts=("facebook.com",),
        login_url="https://www.facebook.com/login",
        cookie_urls=("https://www.facebook.com",),
        session_cookies=("c_user",),
    ),
    Site(
        key="vimeo",
        label="Vimeo",
        hosts=("vimeo.com",),
        login_url="https://vimeo.com/log_in",
        cookie_urls=("https://vimeo.com",),
        session_cookies=("vimeo",),
    ),
    Site(
        key="twitch",
        label="Twitch",
        hosts=("twitch.tv",),
        login_url="https://www.twitch.tv/login",
        cookie_urls=("https://www.twitch.tv",),
        session_cookies=("auth-token",),
    ),
)

_LOGIN_TEXTS = (
    "sign in to confirm",
    "sign in to view",
    "login required",
    "requires authentication",
    "this video is only available for registered users",
    "confirm your age",
    "age-restricted",
    "use --cookies",
    "nsfw",
    "private video",
)


def _host(url: str) -> str:
    """Host en minúsculas sin puerto ni credenciales; ``""`` si no hay."""
    from urllib.parse import urlsplit

    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return ""
    return host.lower()


def site_for(url: str) -> Site | None:
    """Sitio con inicio de sesión conocido al que pertenece ``url``."""
    host = _host(url)
    if not host:
        return None
    for site in SITES:
        for suffix in site.hosts:
            if host == suffix or host.endswith("." + suffix):
                return site
    return None


def firefox_available() -> bool:
    """``True`` si hay un perfil de Firefox que yt-dlp puede usar."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return False
    return (Path(appdata) / _FIREFOX_PROFILES).exists()


def _has_session(site: Site, records: list[CookieRecord]) -> bool:
    """¿Hay alguna cookie que solo exista con la sesión iniciada?"""
    names = {record.name for record in records}
    return any(name in names for name in site.session_cookies)


def cookie_source(url: str, records: list[CookieRecord], dest: Path) -> CookieSource:
    """Origen de cookies: sesión propia si la hay, si no Firefox o nada."""
    site = site_for(url)
    if site is None:
        if not records:
            return (
                CookieSource("browser", "")
                if firefox_available()
                else CookieSource("none", "")
            )
    elif not _has_session(site, records):
        records = []
    if records:
        write_netscape_cookies(records, dest)
        return CookieSource("file", str(Path(dest).resolve()))
    if firefox_available():
        return CookieSource("browser", "")
    return CookieSource("none", "")


def login_required(text: str) -> bool:
    """``True`` si el error de yt-dlp indica que hace falta iniciar sesión."""
    lowered = text.lower()
    return any(fragment in lowered for fragment in _LOGIN_TEXTS)


def write_netscape_cookies(records: Iterable[CookieRecord], dest: Path) -> None:
    """Escribe ``records`` en el formato Netscape que entiende yt-dlp."""
    lines = [_NETSCAPE_HEADER]
    for record in records:
        include_subdomains = "TRUE" if record.domain.startswith(".") else "FALSE"
        secure = "TRUE" if record.secure else "FALSE"
        domain = record.domain
        if record.http_only:
            domain = "#HttpOnly_" + domain
        lines.append(
            "\t".join(
                (
                    domain,
                    include_subdomains,
                    record.path,
                    secure,
                    str(record.expires),
                    record.name,
                    record.value,
                )
            )
        )
    try:
        Path(dest).write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as exc:
        raise CookieError(
            f"No se pudo escribir el fichero de cookies {dest}: {exc}"
        ) from exc
