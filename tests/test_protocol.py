"""Pruebas del módulo protocol."""

from pathlib import Path

import pytest

from joseante import protocol as protocol_module
from joseante.protocol import (
    REGISTRY_KEY,
    ProtocolError,
    build_command,
    is_protocol_url,
    parse_argument,
    register,
)


class _FakeKey:
    """Clave falsa con soporte de `with` para el winreg monkeypatcheado."""

    def __init__(self, path, store):
        self.path = path
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeWinreg:
    """Doble de `winreg` que guarda los valores escritos por `register`."""

    HKEY_CURRENT_USER = object()
    REG_SZ = 1

    def __init__(self, error=None):
        self.store = {}
        self.error = error

    def CreateKey(self, root, path):
        if self.error is not None:
            raise self.error
        self.store.setdefault(path, {})
        return _FakeKey(path, self.store)

    def SetValueEx(self, key, name, reserved, kind, value):
        key.store[key.path][name] = value


@pytest.fixture
def fake_winreg(monkeypatch):
    """Sustituye el `winreg` del módulo por un doble en memoria."""
    fake = FakeWinreg()
    monkeypatch.setattr(protocol_module, "winreg", fake)
    return fake


def _existing_exe(tmp_path: Path) -> Path:
    executable = tmp_path / "joseante.exe"
    executable.write_text("", encoding="utf-8")
    return executable


def test_is_protocol_url_ignores_case_and_rejects_other_schemes():
    assert is_protocol_url("YTDLP://x") is True
    assert is_protocol_url("ytdlp://x") is True
    assert is_protocol_url("https://x") is False


def test_parse_argument_returns_plain_url_unchanged():
    assert parse_argument("https://youtu.be/abc") == "https://youtu.be/abc"


def test_parse_argument_percent_decodes_the_whole_remainder():
    assert (
        parse_argument("ytdlp://https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3Dx")
        == "https://www.youtube.com/watch?v=x"
    )


def test_parse_argument_keeps_query_and_colons_intact():
    assert (
        parse_argument("ytdlp://https://youtu.be/abc?t=10&list=L")
        == "https://youtu.be/abc?t=10&list=L"
    )


def test_parse_argument_strips_trailing_slash_of_fully_encoded_form():
    assert (
        parse_argument(
            "ytdlp://https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3DjNQXAC9IVRw/"
        )
        == "https://www.youtube.com/watch?v=jNQXAC9IVRw"
    )


def test_parse_argument_keeps_trailing_slash_of_unencoded_form():
    assert parse_argument("ytdlp://https://youtu.be/abc/") == "https://youtu.be/abc/"


@pytest.mark.parametrize("arg", ["", "ytdlp://"])
def test_parse_argument_without_url_raises(arg):
    with pytest.raises(ProtocolError):
        parse_argument(arg)


def test_build_command_default_quotes_exe_and_placeholder():
    assert build_command(Path("C:/app/joseante.exe")) == '"C:\\app\\joseante.exe" "%1"'


def test_build_command_inserts_extra_args_before_placeholder():
    command = build_command(Path("C:/app/joseante.exe"), ["-m", "joseante"])

    assert command == '"C:\\app\\joseante.exe" "-m" "joseante" "%1"'


def test_register_writes_url_protocol_icon_and_command(fake_winreg, tmp_path):
    executable = _existing_exe(tmp_path)

    register(executable)

    assert fake_winreg.store[REGISTRY_KEY]["URL Protocol"] == ""
    assert fake_winreg.store[REGISTRY_KEY + r"\DefaultIcon"][""] == (
        f'"{executable}"' + ",0"
    )
    assert fake_winreg.store[REGISTRY_KEY + r"\shell\open\command"][""] == (
        build_command(executable)
    )


def test_register_with_extra_args_writes_them_in_command(fake_winreg, tmp_path):
    executable = _existing_exe(tmp_path)

    register(executable, ["-m", "joseante"])

    assert fake_winreg.store[REGISTRY_KEY + r"\shell\open\command"][""] == (
        build_command(executable, ["-m", "joseante"])
    )


def test_register_is_idempotent(fake_winreg, tmp_path):
    executable = _existing_exe(tmp_path)

    register(executable)
    register(executable)

    assert fake_winreg.store[REGISTRY_KEY]["URL Protocol"] == ""


def test_register_missing_executable_raises(tmp_path):
    missing = tmp_path / "no-existe.exe"

    with pytest.raises(ProtocolError):
        register(missing)


def test_register_wraps_winreg_errors(monkeypatch, tmp_path):
    executable = _existing_exe(tmp_path)
    monkeypatch.setattr(
        protocol_module, "winreg", FakeWinreg(error=PermissionError("acceso denegado"))
    )

    with pytest.raises(ProtocolError, match="acceso denegado"):
        register(executable)
