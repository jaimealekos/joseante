"""Pruebas del módulo updater."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from joseante import updater
from joseante.config import Config
from joseante.proc import ProcessResult, ProcessTimeoutError
from joseante.updater import (
    force_update,
    needs_update,
    parse_last_update,
    run_update,
    update_if_needed,
)

UTC = timezone.utc


def _config(tmp_path: Path, last_update: str = "") -> Config:
    """Config mínima con la marca indicada."""
    return Config(output_dir=tmp_path, last_update=last_update)


def _ok_streaming(*args, **kwargs) -> ProcessResult:
    """Subproceso simulado que terminó bien."""
    return ProcessResult(returncode=0, stdout="", stderr="")


def test_parse_empty_is_none():
    assert parse_last_update("") is None


def test_parse_invalid_is_none():
    assert parse_last_update("no-es-fecha") is None


def test_parse_naive_assumes_utc():
    parsed = parse_last_update("2024-01-01T00:00:00")

    assert parsed == datetime(2024, 1, 1, tzinfo=UTC)


def test_parse_keeps_existing_offset():
    parsed = parse_last_update("2024-01-01T00:00:00+02:00")

    assert parsed is not None
    assert parsed.utcoffset() == timedelta(hours=2)


def test_needs_update_empty_mark():
    assert needs_update("", now=datetime(2024, 1, 1, tzinfo=UTC)) is True


def test_needs_update_25h_ago():
    now = datetime(2024, 1, 2, 1, 0, tzinfo=UTC)

    assert needs_update("2024-01-01T00:00:00+00:00", now=now) is True


def test_needs_update_23h_ago():
    now = datetime(2024, 1, 1, 23, 0, tzinfo=UTC)

    assert needs_update("2024-01-01T00:00:00+00:00", now=now) is False


def test_needs_update_exact_mark():
    now = datetime(2024, 1, 1, tzinfo=UTC)

    assert needs_update("2024-01-01T00:00:00+00:00", now=now) is False


def test_needs_update_custom_interval():
    now = datetime(2024, 1, 1, 2, 0, tzinfo=UTC)

    assert needs_update(
        "2024-01-01T00:00:00+00:00", now=now, interval_hours=1
    ) is True


def test_needs_update_accepts_naive_now():
    assert needs_update("2024-01-01T00:00:00", now=datetime(2024, 1, 2)) is True


def test_run_update_invokes_yt_dlp_with_update_flag(monkeypatch):
    calls = []

    def fake(args, **kwargs):
        calls.append((args, kwargs))
        return ProcessResult(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(updater.proc, "run_streaming", fake)

    run_update("yt-dlp.exe", timeout=5.0)

    assert calls == [(["yt-dlp.exe", "-U"], {"timeout": 5.0})]


def test_run_update_success(monkeypatch):
    monkeypatch.setattr(updater.proc, "run_streaming", _ok_streaming)

    result = run_update()

    assert result.updated is True


def test_run_update_failure_returns_stderr(monkeypatch):
    monkeypatch.setattr(
        updater.proc,
        "run_streaming",
        lambda *a, **k: ProcessResult(returncode=1, stdout="", stderr="fallo de red"),
    )

    result = run_update()

    assert result.updated is False
    assert "fallo de red" in result.message


def test_run_update_timeout_does_not_raise(monkeypatch):
    def fake(*args, **kwargs):
        raise ProcessTimeoutError("agotado")

    monkeypatch.setattr(updater.proc, "run_streaming", fake)

    result = run_update()

    assert result.updated is False
    assert "tiempo máximo" in result.message


def test_update_if_needed_skips_when_recent(monkeypatch, tmp_path):
    called = []

    monkeypatch.setattr(updater.proc, "run_streaming", lambda *a, **k: called.append(1))
    config = _config(tmp_path, "2024-01-01T00:00:00+00:00")

    result = update_if_needed(config, now=datetime(2024, 1, 1, 12, 0, tzinfo=UTC))

    assert result.updated is False
    assert result.message == "actualización no necesaria"
    assert called == []


def test_update_if_needed_success_marks_and_saves(monkeypatch, tmp_path):
    monkeypatch.setattr(updater.proc, "run_streaming", _ok_streaming)
    saved = []
    monkeypatch.setattr(
        updater, "save_config", lambda config, path: saved.append((config, path))
    )
    config = _config(tmp_path)
    now = datetime(2024, 1, 1, 12, 0, tzinfo=UTC)
    path = tmp_path / "config.ini"

    result = update_if_needed(config, path, now=now)

    assert result.updated is True
    assert parse_last_update(config.last_update) == now
    assert saved == [(config, path)]


def test_update_if_needed_failure_keeps_mark(monkeypatch, tmp_path):
    monkeypatch.setattr(
        updater.proc,
        "run_streaming",
        lambda *a, **k: ProcessResult(returncode=1, stdout="", stderr="boom"),
    )
    saved = []
    monkeypatch.setattr(updater, "save_config", lambda *a: saved.append(a))
    config = _config(tmp_path)

    result = update_if_needed(config, now=datetime(2024, 1, 1, tzinfo=UTC))

    assert result.updated is False
    assert config.last_update == ""
    assert saved == []


def test_force_update_runs_even_when_recent(monkeypatch, tmp_path):
    calls = []

    def fake(*args, **kwargs):
        calls.append(1)
        return ProcessResult(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(updater.proc, "run_streaming", fake)
    saved = []
    monkeypatch.setattr(updater, "save_config", lambda config, path: saved.append(path))
    config = _config(tmp_path, "2024-01-01T00:00:00+00:00")
    path = tmp_path / "config.ini"

    result = force_update(config, path)

    assert calls == [1]
    assert result.updated is True
    assert config.last_update != ""
    assert saved == [path]


def test_force_update_timeout_returns_message(monkeypatch, tmp_path):
    def fake(*args, **kwargs):
        raise ProcessTimeoutError("agotado")

    monkeypatch.setattr(updater.proc, "run_streaming", fake)
    config = _config(tmp_path)

    result = force_update(config)

    assert result.updated is False
    assert "tiempo máximo" in result.message


@pytest.mark.parametrize("value", ["", "  ", "ayer"])
def test_parse_invalid_variants(value):
    assert parse_last_update(value) is None
