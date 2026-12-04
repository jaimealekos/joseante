"""Lectura y guardado del INI de ajustes junto al ejecutable.

El fichero `config.ini` vive en la carpeta del exe (o en la raíz del repo en
desarrollo), de modo que recompilar el ejecutable no borra la configuración.
Si al arrancar solo existe el antiguo `config.json`, se migra a `config.ini`.
También se migran los ajustes de un INI antiguo con claves de carpeta.
"""

import configparser
import ctypes
import io
import json
import os
import sys
import tempfile
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path

from . import secret

CONFIG_FILE_NAME = "config.ini"
LEGACY_CONFIG_FILE_NAME = "config.json"
CONFIG_SECTION = "joseante"
COOKIES_FILE_NAME = "cookies.txt"
READ_ONLY_NOTICE = (
    "La carpeta del programa no admite cambios: los ajustes no se guardarán. "
    "Mueve joseante a otra carpeta."
)

OUTPUT_DIR_NAME = "joseante"
DATA_DIR_NAME = "joseante"
_DOWNLOADS_FOLDER_ID = (0x374DE290, 0x123F, 0x4565, 0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B)
MP3_BITRATES = ("max", "320", "256", "192", "160", "128")
VIDEO_QUALITIES = ("max", "2160", "1440", "1080", "720", "480")
AUDIO_FORMATS = ("mp3", "original")
TABS = ("video", "audio")
DEFAULT_TAB = "video"
DEFAULT_VIDEO_QUALITY = "max"
DEFAULT_AUDIO_FORMAT = "mp3"
DEFAULT_SUBTITLE_LANGS = "es,en"
# Claves del esquema anterior; solo se leen para migrar, nunca se escriben.
LEGACY_DIR_KEYS = ("download_dir", "move_when_done", "move_dir")

# Fuentes de búsqueda de pistas, en su orden de prueba por defecto.
DEFAULT_SOURCE_ORDER = ("soulseek", "ytmusic", "youtube", "soundcloud", "bandcamp")
_SOURCE_SEPARATOR = ","

SOULSEEK_QUALITIES = ("flac", "flacPreferido", "cualquiera")
DEFAULT_SOULSEEK_QUALITY = "flacPreferido"
DEFAULT_SOULSEEK_PORT = 2234
MIN_SOULSEEK_PORT = 1024
MAX_SOULSEEK_PORT = 65535
DEFAULT_SOULSEEK_WAIT = 180  # segundos sin recibir bytes
MIN_SOULSEEK_WAIT = 30
DEFAULT_SOULSEEK_QUEUE_AUTO = 30  # segundos antes de usar la alternativa; 0 = sin plazo

# Claves escritas en el INI, todas dentro de la sección `[joseante]`.
KNOWN_KEYS = (
    "output_dir",
    "tab",
    "video_quality",
    "subtitles",
    "subtitle_langs",
    "audio_format",
    "mp3_bitrate",
    "close_when_done",
    "play_sound_when_done",
    "notify_when_done",
    "first_run_done",
    "cookies_file",
    "last_update",
    "source_order",
    "source_off",
    "soulseek_user",
    "soulseek_password",
    "soulseek_quality",
    "soulseek_port",
    "soulseek_wait",
    "soulseek_queue_auto",
    "log_lines",
)

# Claves booleanas admitidas, todas validadas igual.
_BOOL_KEYS = (
    "close_when_done",
    "play_sound_when_done",
    "notify_when_done",
    "first_run_done",
)

# Cabecera legible que precede a la sección; configparser la trata como comentario.
_INI_HEADER = (
    "# Ajustes de joseante. Editable a mano; se conserva al recompilar el exe.\n"
    "# Las rutas relativas se resuelven contra la carpeta del ejecutable.\n"
    "# soulseek_queue_auto: segundos antes de usar la alternativa en la cola "
    "de Soulseek; 0 = esperar siempre.\n"
)

_TRUE_TOKENS = frozenset({"true", "1", "yes", "on"})
_FALSE_TOKENS = frozenset({"false", "0", "no", "off"})


class ConfigError(Exception):
    """El fichero de configuración existe pero no es válido."""


@dataclass
class Config:
    """Ajustes de la aplicación cargados desde `config.ini`."""

    output_dir: Path  # carpeta destino única (descarga y resultado)
    tab: str = DEFAULT_TAB  # "video" | "audio"
    video_quality: str = DEFAULT_VIDEO_QUALITY  # uno de VIDEO_QUALITIES
    subtitles: bool = False
    subtitle_langs: str = DEFAULT_SUBTITLE_LANGS  # códigos separados por comas
    audio_format: str = DEFAULT_AUDIO_FORMAT  # "mp3" | "original"
    mp3_bitrate: str = "max"  # uno de MP3_BITRATES
    close_when_done: bool = False
    play_sound_when_done: bool = False
    notify_when_done: bool = True
    first_run_done: bool = False  # false = mostrar la bienvenida al abrir
    cookies_file: Path = field(default_factory=lambda: data_dir() / COOKIES_FILE_NAME)
    last_update: str = ""  # ISO-8601 UTC; "" = nunca
    source_order: tuple[str, ...] = DEFAULT_SOURCE_ORDER  # siempre todas
    source_off: tuple[str, ...] = ()  # fuentes desmarcadas
    soulseek_user: str = ""
    soulseek_password: str = ""  # en claro en memoria; en el INI va cifrada con DPAPI
    soulseek_quality: str = DEFAULT_SOULSEEK_QUALITY  # uno de SOULSEEK_QUALITIES
    soulseek_port: int = DEFAULT_SOULSEEK_PORT
    soulseek_wait: int = DEFAULT_SOULSEEK_WAIT
    soulseek_queue_auto: int = DEFAULT_SOULSEEK_QUEUE_AUTO  # 0 = sin plazo
    log_lines: int = 0  # líneas de la bitácora; 0 = tamaño por defecto
    load_notice: str = ""  # aviso de la carga para la bitácora; no se guarda


class _GUID(ctypes.Structure):
    """Identificador de carpeta conocida de Windows."""

    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def app_dir() -> Path:
    """Carpeta del ejecutable si `sys.frozen`; si no, la raíz del repo."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _is_writable(folder: Path) -> bool:
    """Comprueba si se puede crear un fichero temporal en `folder`."""
    try:
        with tempfile.NamedTemporaryFile(prefix=".joseante-", dir=folder):
            pass
    except OSError:
        return False
    return True


def data_dir() -> Path:
    """Carpeta de datos: la del exe si ya tiene config o se puede escribir."""
    base = app_dir()
    if (base / CONFIG_FILE_NAME).exists() or _is_writable(base):
        return base
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / DATA_DIR_NAME


def _downloads_dir() -> Path:
    """Carpeta de Descargas del usuario; `%USERPROFILE%\\Downloads` si falla."""
    try:
        folder_id = _GUID(*_DOWNLOADS_FOLDER_ID[:3], _DOWNLOADS_FOLDER_ID[3:])
        path = ctypes.c_wchar_p()
        result = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref(folder_id), 0, None, ctypes.byref(path)
        )
        if result == 0 and path.value:
            value = path.value
            ctypes.windll.ole32.CoTaskMemFree(path)
            return Path(value)
    except (AttributeError, OSError):
        pass
    # Respaldo si la carpeta conocida de Windows no está disponible.
    profile = os.environ.get("USERPROFILE") or str(Path.home())
    return Path(profile) / "Downloads"


def default_config_path() -> Path:
    """Ruta del `config.ini` en la carpeta de datos."""
    return data_dir() / CONFIG_FILE_NAME


def default_config() -> Config:
    """Ajustes por defecto con las rutas ya resueltas."""
    base = data_dir()
    return Config(
        output_dir=_downloads_dir() / OUTPUT_DIR_NAME,
        cookies_file=base / COOKIES_FILE_NAME,
    )


def _resolve_path(value: Path) -> Path:
    """Resuelve una ruta relativa contra `data_dir()`; deja la absoluta igual."""
    if value.is_absolute():
        return value
    return data_dir() / value


def _type_name(value: object) -> str:
    """Nombre legible del tipo de un valor."""
    return type(value).__name__


def _require_str(key: str, value: object, path: Path) -> str:
    """Exige una cadena y lanza `ConfigError` con la clave y los tipos."""
    if not isinstance(value, str):
        raise ConfigError(
            f"«{key}» en {path}: se esperaba str y se encontró {_type_name(value)}"
        )
    return value


def _parse_bool(key: str, value: object, path: Path) -> bool:
    """Acepta un bool o su texto (`true`/`yes`/`1`/`on` y lo contrario)."""
    if isinstance(value, bool):
        return value
    token = _require_str(key, value, path).strip().lower()
    if token in _TRUE_TOKENS:
        return True
    if token in _FALSE_TOKENS:
        return False
    raise ConfigError(
        f"«{key}» en {path}: se esperaba true o false y se encontró {value!r}"
    )


def _parse_int(key: str, value: object, path: Path) -> int:
    """Acepta un entero o su texto; `bool` es subclase de `int` y se rechaza."""
    if isinstance(value, bool):
        raise ConfigError(
            f"«{key}» en {path}: se esperaba int y se encontró bool"
        )
    if isinstance(value, int):
        return value
    text = _require_str(key, value, path).strip()
    try:
        return int(text)
    except ValueError as exc:
        raise ConfigError(
            f"«{key}» en {path}: se esperaba int y se encontró {value!r}"
        ) from exc


def _parse_path(key: str, value: object, path: Path, default: Path) -> Path:
    """Convierte a ruta; un valor vacío o ausente deja el default."""
    if value is None:
        return default
    text = _require_str(key, value, path).strip()
    if not text:
        return default
    return _resolve_path(Path(text))


def _parse_bitrate(key: str, value: object, path: Path) -> str:
    """Normaliza una clave de bitrate y exige que esté en `MP3_BITRATES`."""
    text = _require_str(key, value, path).strip().lower()
    if text not in MP3_BITRATES:
        allowed = ", ".join(MP3_BITRATES)
        raise ConfigError(
            f"«{key}» en {path}: se esperaba uno de {allowed} "
            f"y se encontró {value!r}"
        )
    return text


def _source_ids(key: str, value: object, path: Path) -> tuple[str, ...]:
    """Ids conocidos y sin repetir de una lista separada por comas."""
    text = _require_str(key, value, path)
    items = (item.strip() for item in text.split(_SOURCE_SEPARATOR))
    return tuple(dict.fromkeys(i for i in items if i in DEFAULT_SOURCE_ORDER))


def _parse_source_order(value: object, path: Path) -> tuple[str, ...]:
    """Orden pedido, con las fuentes que falten al final en su orden por defecto."""
    listed = _source_ids("source_order", value, path)
    return listed + tuple(i for i in DEFAULT_SOURCE_ORDER if i not in listed)


def _parse_source_off(value: object, path: Path) -> tuple[str, ...]:
    """Fuentes desmarcadas; si estarían todas fuera, quedan todas activas."""
    listed = _source_ids("source_off", value, path)
    return () if len(listed) == len(DEFAULT_SOURCE_ORDER) else listed


def _int_in_range(
    key: str, value: object, path: Path, low: int, high: float, default: int
) -> int:
    """Entero entre `low` y `high`; cualquier otro valor da el defecto."""
    try:
        number = _parse_int(key, value, path)
    except ConfigError:
        return default
    return number if low <= number <= high else default


def _apply_sources_and_soulseek(config: Config, values: dict, path: Path) -> None:
    """Lleva a `config` las claves de fuentes y Soulseek presentes en `values`."""
    if "source_order" in values:
        config.source_order = _parse_source_order(values["source_order"], path)
    if "source_off" in values:
        config.source_off = _parse_source_off(values["source_off"], path)
    if "soulseek_user" in values:
        config.soulseek_user = _require_str("soulseek_user", values["soulseek_user"], path)
    if "soulseek_password" in values:
        stored = _require_str("soulseek_password", values["soulseek_password"], path)
        try:
            config.soulseek_password = secret.unprotect(stored)
        except secret.SecretError as exc:
            config.soulseek_password = ""
            config.load_notice = (
                f"No se pudo descifrar la contraseña de Soulseek ({exc}); "
                "vuelve a escribirla en la pestaña Audio."
            )
    if values.get("soulseek_quality") in SOULSEEK_QUALITIES:
        config.soulseek_quality = values["soulseek_quality"]
    if "soulseek_port" in values:
        config.soulseek_port = _int_in_range(
            "soulseek_port",
            values["soulseek_port"],
            path,
            MIN_SOULSEEK_PORT,
            MAX_SOULSEEK_PORT,
            DEFAULT_SOULSEEK_PORT,
        )
    if "soulseek_wait" in values:
        config.soulseek_wait = _int_in_range(
            "soulseek_wait",
            values["soulseek_wait"],
            path,
            MIN_SOULSEEK_WAIT,
            float("inf"),
            DEFAULT_SOULSEEK_WAIT,
        )
    if "soulseek_queue_auto" in values:
        config.soulseek_queue_auto = _int_in_range(
            "soulseek_queue_auto",
            values["soulseek_queue_auto"],
            path,
            0,
            float("inf"),
            DEFAULT_SOULSEEK_QUEUE_AUTO,
        )
    if "log_lines" in values:
        config.log_lines = _int_in_range(
            "log_lines", values["log_lines"], path, 0, float("inf"), 0
        )


def _migrated_output_dir(values: dict, path: Path, default: Path) -> Path:
    """Deduce `output_dir` de las claves antiguas, ignorando las mal formadas.

    Se toma `move_dir` cuando `move_when_done` es verdadero y no está vacío;
    si no, `download_dir`; si tampoco hay, el valor por defecto.
    """
    legacy = {key: values[key] for key in LEGACY_DIR_KEYS if key in values}
    try:
        wants_move = (
            _parse_bool("move_when_done", legacy["move_when_done"], path)
            if "move_when_done" in legacy
            else False
        )
    except ConfigError:
        wants_move = False
    preferred = ("move_dir", "download_dir") if wants_move else ("download_dir",)
    for key in preferred:
        if key not in legacy:
            continue
        try:
            resolved = _parse_path(key, legacy[key], path, default)
        except ConfigError:
            continue
        if resolved != default:
            return resolved
    return default


def _config_from_mapping(values: dict, path: Path) -> Config:
    """Combina los defaults con un mapping clave→valor (INI o JSON heredado)."""
    config = default_config()

    if "output_dir" in values:
        config.output_dir = _parse_path(
            "output_dir", values["output_dir"], path, config.output_dir
        )
    else:
        config.output_dir = _migrated_output_dir(values, path, config.output_dir)

    for key in _BOOL_KEYS:
        if key in values:
            setattr(config, key, _parse_bool(key, values[key], path))

    # Las claves nuevas no abortan la carga: un valor raro deja el defecto.
    if values.get("tab") in TABS:
        config.tab = values["tab"]
    if values.get("video_quality") in VIDEO_QUALITIES:
        config.video_quality = values["video_quality"]
    if values.get("audio_format") in AUDIO_FORMATS:
        config.audio_format = values["audio_format"]
    if "subtitles" in values:
        try:
            config.subtitles = _parse_bool("subtitles", values["subtitles"], path)
        except ConfigError:
            config.subtitles = False
    if "subtitle_langs" in values:
        try:
            langs = _require_str(
                "subtitle_langs", values["subtitle_langs"], path
            ).strip()
        except ConfigError:
            langs = ""
        config.subtitle_langs = langs or DEFAULT_SUBTITLE_LANGS

    if "mp3_bitrate" in values:
        config.mp3_bitrate = _parse_bitrate(
            "mp3_bitrate", values["mp3_bitrate"], path
        )
    elif "spotify_bitrate" in values:
        # Clave retirada: se hereda su valor si el INI antiguo no trae la nueva.
        try:
            config.mp3_bitrate = _parse_bitrate(
                "spotify_bitrate", values["spotify_bitrate"], path
            )
        except ConfigError:
            config.mp3_bitrate = "max"

    if "cookies_file" in values:
        config.cookies_file = _parse_path(
            "cookies_file", values["cookies_file"], path, config.cookies_file
        )

    if "last_update" in values:
        config.last_update = _require_str("last_update", values["last_update"], path)

    _apply_sources_and_soulseek(config, values, path)
    return config


def _read_legacy_json() -> tuple[dict, Path] | None:
    """Lee el antiguo `config.json` junto al exe; `None` si no sirve."""
    legacy_path = app_dir() / LEGACY_CONFIG_FILE_NAME
    if not legacy_path.exists():
        return None
    try:
        raw = json.loads(legacy_path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError, OSError):
        return None
    if not isinstance(raw, dict):
        return None
    return raw, legacy_path


def _new_parser() -> configparser.ConfigParser:
    """Parser sin interpolación (las rutas pueden llevar `%`)."""
    return configparser.ConfigParser(interpolation=None)


def _read_only_notice(config: Config, config_path: Path) -> None:
    """Avisa si el INI vive en una carpeta del programa que no admite escritura."""
    if config_path.parent == app_dir() and not _is_writable(app_dir()):
        config.load_notice = (
            f"{config.load_notice} {READ_ONLY_NOTICE}".strip()
        )


def load_config(path: Path | None = None) -> Config:
    """Carga los ajustes, creando el INI con defaults si no existe.

    Aplica los defaults a las claves ausentes, valida los tipos y resuelve las
    rutas relativas contra `app_dir()`. Si la ruta por defecto no existe pero sí
    el antiguo `config.json`, migra sus valores al nuevo `config.ini`. Lanza
    `ConfigError` si el INI está corrupto o tiene una clave de tipo incorrecto.
    """
    explicit = path is not None
    config_path = Path(path) if explicit else default_config_path()
    if not config_path.exists():
        if not explicit:
            legacy = _read_legacy_json()
            if legacy is not None:
                values, legacy_path = legacy
                config = _config_from_mapping(values, legacy_path)
                save_config(config, config_path)
                return config
        config = default_config()
        save_config(config, config_path)
        return config

    parser = _new_parser()
    try:
        parser.read(config_path, encoding="utf-8")
    except (configparser.Error, UnicodeDecodeError, OSError) as exc:
        raise ConfigError(
            f"El fichero de configuración {config_path} no es un INI válido: "
            "corrígelo o bórralo para regenerarlo"
        ) from exc

    if not parser.has_section(CONFIG_SECTION):
        raise ConfigError(
            f"El fichero de configuración {config_path} no tiene la sección "
            f"[{CONFIG_SECTION}]; corrígelo o bórralo para regenerarlo"
        )

    config = _config_from_mapping(dict(parser.items(CONFIG_SECTION)), config_path)
    _read_only_notice(config, config_path)
    return config


def _to_ini_value(value: object) -> str:
    """Convierte un valor del config a texto para el INI."""
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (tuple, list)):
        return _SOURCE_SEPARATOR.join(value)
    return str(value)


def save_config(config: Config, path: Path | None = None) -> None:
    """Escribe el INI en la sección `[joseante]`, con UTF-8 y cabecera legible.

    Crea el directorio padre si falta.
    """
    config_path = default_config_path() if path is None else Path(path)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    parser = _new_parser()
    values = {key: _to_ini_value(getattr(config, key)) for key in KNOWN_KEYS}
    values["soulseek_password"] = secret.protect(config.soulseek_password)
    parser[CONFIG_SECTION] = values
    buffer = io.StringIO()
    parser.write(buffer)
    config_path.write_text(_INI_HEADER + buffer.getvalue(), encoding="utf-8")
