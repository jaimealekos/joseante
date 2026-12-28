"""Herramientas externas: instalación en la carpeta del programa y actualización.

yt-dlp, ffmpeg, ffprobe y deno viven junto al ejecutable. Al arrancar se comprueba
si faltan o si salió una versión nueva; la marca de la última comprobación vive en
``herramientas.json``. Nunca lanza: informa por ``on_message`` y sigue con las demás.
"""

import json
import os
import shutil
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.request import Request, urlopen

from . import updater

STATE_FILE_NAME = "herramientas.json"
INTERVAL_HOURS = updater.INTERVAL_HOURS

LEVEL_INFO = "info"
LEVEL_OK = "ok"
LEVEL_WARN = "warn"
LEVEL_ERROR = "error"

HTTP_TIMEOUT_SECONDS = 60.0
HTTP_USER_AGENT = "joseante"

YTDLP_VERSION_URL = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
YTDLP_DOWNLOAD_URL = (
    "https://github.com/yt-dlp/yt-dlp/releases/download/{version}/yt-dlp.exe"
)
FFMPEG_VERSION_URL = "https://www.gyan.dev/ffmpeg/builds/release-version"
FFMPEG_DOWNLOAD_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
DENO_VERSION_URL = "https://api.github.com/repos/denoland/deno/releases/latest"
DENO_DOWNLOAD_URL = (
    "https://github.com/denoland/deno/releases/download/{version}/"
    "deno-x86_64-pc-windows-msvc.zip"
)


@dataclass(frozen=True)
class ToolsResult:
    """Resultado de `ensure_tools`: si están todas y qué herramienta falló."""

    ok: bool
    failures: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class _Tool:
    """Una herramienta: sus ficheros, de dónde sale la versión y su descarga."""

    key: str
    files: tuple[str, ...]
    version_url: str
    download_url: str
    archive: bool = False
    version_is_json: bool = False


TOOLS = (
    _Tool(
        "yt-dlp",
        ("yt-dlp.exe",),
        YTDLP_VERSION_URL,
        YTDLP_DOWNLOAD_URL,
        version_is_json=True,
    ),
    _Tool(
        "ffmpeg",
        ("ffmpeg.exe", "ffprobe.exe"),
        FFMPEG_VERSION_URL,
        FFMPEG_DOWNLOAD_URL,
        archive=True,
    ),
    _Tool(
        "deno",
        ("deno.exe",),
        DENO_VERSION_URL,
        DENO_DOWNLOAD_URL,
        archive=True,
        version_is_json=True,
    ),
)


class _FetchError(Exception):
    """Falló la petición HTTP de una herramienta."""


def _http_get(url: str) -> bytes:
    """Descarga una URL con la identificación y el tiempo máximo de la app."""
    request = Request(url, headers={"User-Agent": HTTP_USER_AGENT})
    with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        return response.read()


def prepend_to_path(folder: Path) -> None:
    """Pone ``folder`` el primero en el PATH, sin dejarlo repetido."""
    target = os.path.normcase(str(folder))
    entries = [
        entry
        for entry in os.environ.get("PATH", "").split(os.pathsep)
        if os.path.normcase(entry) != target
    ]
    os.environ["PATH"] = os.pathsep.join([str(folder), *entries])


def ensure_tools(
    folder: Path,
    on_message: Callable[[str, str], None],
    *,
    now: datetime | None = None,
    interval_hours: int = INTERVAL_HOURS,
    http_get: Callable[[str], bytes] = _http_get,
) -> ToolsResult:
    """Instala lo que falta y actualiza lo que tenga versión nueva; nunca lanza."""
    folder = Path(folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        on_message(f"No se pudo crear la carpeta de herramientas: {exc}.", LEVEL_ERROR)
        failures = tuple((tool.key, str(exc)) for tool in TOOLS)
        return ToolsResult(False, failures)

    state_path = folder / STATE_FILE_NAME
    state = _load_state(state_path, on_message)
    versions = state["versions"]
    moment = datetime.now(timezone.utc) if now is None else now
    due = updater.needs_update(
        state.get("checked", ""), now=moment, interval_hours=interval_hours
    )
    network_ok = True
    failures: list[tuple[str, str]] = []

    for tool in TOOLS:
        missing = _has_missing(folder, tool)
        if not missing and not due:
            continue
        try:
            version = _latest_version(tool, http_get)
            if missing:
                on_message(f"Instalando {tool.key} {version}…", LEVEL_INFO)
                _install(folder, tool, version, http_get, on_message)
                versions[tool.key] = version
                _save_state(state_path, state, on_message)
                on_message(f"{tool.key} {version} instalado.", LEVEL_OK)
            elif versions.get(tool.key) != version:
                on_message(f"Actualizando {tool.key} a {version}…", LEVEL_INFO)
                _install(folder, tool, version, http_get, on_message)
                versions[tool.key] = version
                _save_state(state_path, state, on_message)
                on_message(f"{tool.key} actualizado a {version}.", LEVEL_OK)
        except _FetchError as exc:
            network_ok = False
            error = exc.__cause__ or exc
            _report_failure(folder, tool, error, on_message)
            failures.append((tool.key, str(error)))
        except Exception as exc:  # zip, disco o respuesta inesperada
            _report_failure(folder, tool, exc, on_message)
            failures.append((tool.key, str(exc)))

    if due and network_ok:
        state["checked"] = _as_utc(moment).isoformat()
        _save_state(state_path, state, on_message)

    return ToolsResult(
        all(_is_present(folder, tool) for tool in TOOLS), tuple(failures)
    )


def _has_missing(folder: Path, tool: _Tool) -> bool:
    return any(not (folder / name).is_file() for name in tool.files)


def _is_present(folder: Path, tool: _Tool) -> bool:
    return all((folder / name).is_file() for name in tool.files)


def _report_failure(
    folder: Path,
    tool: _Tool,
    exc: object,
    on_message: Callable[[str, str], None],
) -> None:
    """Avisa del fallo; si queda la versión anterior, es solo un aviso."""
    if _is_present(folder, tool):
        message = (
            f"No se pudo actualizar {tool.key}: {exc}. Se seguirá usando la versión "
            "anterior; se reintentará en el próximo arranque."
        )
        on_message(message, LEVEL_WARN)
    else:
        message = (
            f"No se pudo instalar {tool.key}: {exc}. "
            "Se reintentará en el próximo arranque."
        )
        on_message(message, LEVEL_ERROR)


def _load_state(path: Path, on_message: Callable[[str, str], None]) -> dict:
    """Lee ``herramientas.json``; ausente o ilegible cuenta como vacío."""
    empty = {"versions": {}, "checked": ""}
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return empty
    except OSError as exc:
        on_message(
            f"No se pudo leer {path.name}: {exc}. Se trata como vacío.", LEVEL_WARN
        )
        return empty
    try:
        data = json.loads(raw)
        versions = data["versions"]
        checked = data["checked"]
        if not isinstance(versions, dict) or not isinstance(checked, str):
            raise ValueError("estructura inesperada")
    except (ValueError, KeyError, TypeError) as exc:
        on_message(
            f"{path.name} está corrupto: {exc}. Se trata como vacío.", LEVEL_WARN
        )
        return empty
    return {
        "versions": {str(key): str(value) for key, value in versions.items()},
        "checked": checked,
    }


def _save_state(
    path: Path, state: dict, on_message: Callable[[str, str], None]
) -> None:
    """Escribe el estado; un fallo de disco se avisa y no detiene el resto."""
    try:
        path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except OSError as exc:
        on_message(f"No se pudo guardar {path.name}: {exc}.", LEVEL_ERROR)


def _as_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _fetch(url: str, http_get: Callable[[str], bytes]) -> bytes:
    try:
        return http_get(url)
    except Exception as exc:
        raise _FetchError(str(exc)) from exc


def _latest_version(tool: _Tool, http_get: Callable[[str], bytes]) -> str:
    """Versión más reciente según el endpoint de la herramienta."""
    text = _fetch(tool.version_url, http_get).decode("utf-8", errors="replace").strip()
    if tool.version_is_json:
        try:
            text = str(json.loads(text)["tag_name"]).strip()
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"respuesta de versión no válida: {exc}") from exc
    if not text:
        raise ValueError("respuesta de versión vacía")
    return text


def _install(
    folder: Path,
    tool: _Tool,
    version: str,
    http_get: Callable[[str], bytes],
    on_message: Callable[[str, str], None],
) -> None:
    """Descarga a ``.new`` y sustituye; si algo falla, deja el destino como estaba."""
    payload = _fetch(tool.download_url.format(version=version), http_get)
    created: list[Path] = []
    try:
        if not tool.archive:
            target = folder / tool.files[0]
            temporary = _temporary(target)
            temporary.write_bytes(payload)
            created.append(temporary)
            _replace(temporary, target, on_message)
            return
        archive = folder / f"{tool.key}.zip.new"
        archive.write_bytes(payload)
        created.append(archive)
        _extract_members(archive, folder, tool, created)
        for name in tool.files:
            temporary = _temporary(folder / name)
            _replace(temporary, folder / name, on_message)
    finally:
        for path in created:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                on_message(f"No se pudo borrar {path.name}: {exc}.", LEVEL_WARN)


def _temporary(target: Path) -> Path:
    return target.with_name(target.name + ".new")


def _extract_members(
    archive: Path, folder: Path, tool: _Tool, created: list[Path]
) -> None:
    """Extrae solo los ficheros buscados, por nombre base, a su ``.new``."""
    try:
        with zipfile.ZipFile(archive) as bundle:
            found: dict[str, zipfile.ZipInfo] = {}
            for info in bundle.infolist():
                base = info.filename.replace("\\", "/").rsplit("/", 1)[-1]
                if base in tool.files and base not in found:
                    found[base] = info
            for name in tool.files:
                if name not in found:
                    raise FileNotFoundError(f"el zip no trae {name}")
            for name in tool.files:
                temporary = _temporary(folder / name)
                with bundle.open(found[name]) as source, temporary.open("wb") as sink:
                    shutil.copyfileobj(source, sink)
                created.append(temporary)
    except zipfile.BadZipFile as exc:
        raise ValueError(f"el zip no es válido: {exc}") from exc


def _replace(
    temporary: Path, target: Path, on_message: Callable[[str, str], None]
) -> None:
    """Sustituye el destino guardando el anterior como ``.old``."""
    if target.exists():
        old = target.with_name(target.name + ".old")
        if old.exists():
            try:
                old.unlink()
            except OSError as exc:
                on_message(
                    f"No se pudo borrar {old.name}: {exc}. Se deja como está.",
                    LEVEL_WARN,
                )
        os.replace(target, old)
    os.replace(temporary, target)
