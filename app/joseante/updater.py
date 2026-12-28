"""Decisión y ejecución de la actualización de yt-dlp."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import proc
from .config import Config, save_config

INTERVAL_HOURS = 24


class UpdateError(Exception):
    """yt-dlp no pudo actualizarse."""


@dataclass(frozen=True)
class UpdateResult:
    """Resultado inmutable de un intento de actualización."""

    updated: bool
    message: str


def parse_last_update(value: str) -> datetime | None:
    """Interpreta una marca ISO-8601; `None` si está vacía o es inválida.

    Si la marca no trae zona horaria se asume UTC.
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def needs_update(
    last_update: str, *, now: datetime, interval_hours: int = INTERVAL_HOURS
) -> bool:
    """Decide si toca actualizar según la marca y el intervalo en horas."""
    last = parse_last_update(last_update)
    if last is None:
        return True
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now - last >= timedelta(hours=interval_hours)


def run_update(yt_dlp: str = "yt-dlp", *, timeout: float = 180.0) -> UpdateResult:
    """Ejecuta `yt-dlp -U`; nunca lanza, informa del fallo en el resultado."""
    try:
        result = proc.run_streaming([yt_dlp, "-U"], timeout=timeout)
    except proc.ProcessTimeoutError:
        return UpdateResult(False, "tiempo máximo superado")
    if result.returncode == 0:
        return UpdateResult(True, "yt-dlp actualizado")
    return UpdateResult(False, result.stderr.strip())


def update_if_needed(
    config: Config,
    config_path: Path | None = None,
    *,
    now: datetime | None = None,
    interval_hours: int = INTERVAL_HOURS,
) -> UpdateResult:
    """Actualiza solo si la marca supera el intervalo y guarda la nueva marca."""
    moment = datetime.now(timezone.utc) if now is None else now
    if not needs_update(config.last_update, now=moment, interval_hours=interval_hours):
        return UpdateResult(False, "actualización no necesaria")
    result = run_update()
    if result.updated:
        _mark_updated(config, config_path, moment)
    return result


def force_update(config: Config, config_path: Path | None = None) -> UpdateResult:
    """Ejecuta la actualización siempre y actualiza la marca si tiene éxito."""
    result = run_update()
    if result.updated:
        _mark_updated(config, config_path, datetime.now(timezone.utc))
    return result


def _mark_updated(
    config: Config, config_path: Path | None, moment: datetime
) -> None:
    """Fija la marca ISO-8601 UTC y guarda la configuración."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    config.last_update = moment.astimezone(timezone.utc).isoformat()
    save_config(config, config_path)
