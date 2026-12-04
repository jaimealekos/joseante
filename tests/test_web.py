"""Pruebas de `web`: GET de texto y descarga a fichero, sin red."""

import io
import json
import threading
import urllib.error
from pathlib import Path

import pytest

from joseante import proc, web


class _FakeResponse:
    """Doble de la respuesta de `urlopen` con `read`, `headers` y contexto."""

    def __init__(self, body: bytes, headers: dict | None = None) -> None:
        self._body = io.BytesIO(body)
        self.headers = headers if headers is not None else {}

    def read(self, size: int = -1) -> bytes:
        return self._body.read(size)

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc) -> bool:
        return False


class _FailingResponse:
    """Doble que entrega el primer trozo y luego falla la red."""

    def __init__(self, first_chunk: bytes, headers: dict | None = None) -> None:
        self._first = first_chunk
        self._served = False
        self.headers = headers if headers is not None else {}

    def read(self, size: int = -1) -> bytes:
        if self._served:
            raise urllib.error.URLError("corte de red")
        self._served = True
        return self._first

    def __enter__(self) -> "_FailingResponse":
        return self

    def __exit__(self, *exc) -> bool:
        return False


def _install(monkeypatch, producer):
    """Sustituye `urlopen` y guarda la `Request` y el `timeout` recibidos."""
    captured: dict = {}

    def fake_urlopen(request, timeout=None):
        captured["request"] = request
        captured["timeout"] = timeout
        outcome = producer()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(web.urllib.request, "urlopen", fake_urlopen)
    return captured


def test_fetch_text_decodes_and_sends_user_agent(monkeypatch):
    body = "hola".encode("utf-8")
    captured = _install(
        monkeypatch,
        lambda: _FakeResponse(body, {"Content-Type": "text/plain; charset=utf-8"}),
    )

    text = web.fetch_text("https://example.com/pagina")

    assert text == "hola"
    request = captured["request"]
    assert request.get_header("User-agent") == web.USER_AGENT
    assert request.get_header("Accept-language") == "es-ES,es;q=0.9,en;q=0.8"


def test_fetch_text_uses_charset_from_content_type(monkeypatch):
    body = "canción".encode("latin-1")
    _install(
        monkeypatch,
        lambda: _FakeResponse(body, {"Content-Type": "text/html; charset=iso-8859-1"}),
    )

    assert web.fetch_text("https://example.com/cancion") == "canción"


def test_fetch_text_defaults_to_utf8_and_passes_timeout(monkeypatch):
    body = "canción".encode("utf-8")
    captured = _install(monkeypatch, lambda: _FakeResponse(body, {}))

    text = web.fetch_text("https://example.com/sin-charset", timeout=5.0)

    assert text == "canción"
    assert captured["timeout"] == 5.0



def test_fetch_to_file_writes_chunks_and_progress(monkeypatch, tmp_path):
    body = b"x" * 150_000
    _install(monkeypatch, lambda: _FakeResponse(body, {"Content-Length": "150000"}))
    calls: list[tuple[int, int | None]] = []
    dest = tmp_path / "salida.bin"

    result = web.fetch_to_file(
        "https://example.com/f", dest, on_progress=lambda done, total: calls.append((done, total))
    )

    assert result == dest
    assert dest.read_bytes() == body
    assert not (tmp_path / "salida.bin.part").exists()
    assert calls == [
        (web.CHUNK_SIZE, 150000),
        (2 * web.CHUNK_SIZE, 150000),
        (150000, 150000),
    ]


def test_fetch_to_file_without_content_length_reports_none(monkeypatch, tmp_path):
    _install(monkeypatch, lambda: _FakeResponse(b"datos", {}))
    totals: list[int | None] = []

    web.fetch_to_file(
        "https://example.com/f",
        tmp_path / "salida.bin",
        on_progress=lambda done, total: totals.append(total),
    )

    assert totals
    assert all(total is None for total in totals)


def test_fetch_to_file_non_numeric_content_length_reports_none(monkeypatch, tmp_path):
    _install(monkeypatch, lambda: _FakeResponse(b"datos", {"Content-Length": "abc"}))
    totals: list[int | None] = []

    web.fetch_to_file(
        "https://example.com/f",
        tmp_path / "salida.bin",
        on_progress=lambda done, total: totals.append(total),
    )

    assert totals
    assert all(total is None for total in totals)


def test_fetch_to_file_cancelled_before_start_leaves_nothing(monkeypatch, tmp_path):
    _install(monkeypatch, lambda: _FakeResponse(b"datos", {"Content-Length": "5"}))
    cancel = threading.Event()
    cancel.set()
    dest = tmp_path / "salida.bin"

    with pytest.raises(web.WebError, match="cancelado"):
        web.fetch_to_file("https://example.com/f", dest, cancel=cancel)

    assert not dest.exists()
    assert not (tmp_path / "salida.bin.part").exists()


def test_fetch_to_file_cancelled_after_first_chunk_leaves_nothing(monkeypatch, tmp_path):
    _install(monkeypatch, lambda: _FakeResponse(b"x" * 150_000, {"Content-Length": "150000"}))
    cancel = threading.Event()
    dest = tmp_path / "salida.bin"

    def on_progress(done, total):
        cancel.set()

    with pytest.raises(web.WebError, match="cancelado"):
        web.fetch_to_file("https://example.com/f", dest, on_progress=on_progress, cancel=cancel)

    assert not dest.exists()
    assert not (tmp_path / "salida.bin.part").exists()


def test_fetch_to_file_network_error_mid_download_removes_part(monkeypatch, tmp_path):
    _install(monkeypatch, lambda: _FailingResponse(b"x" * 1000, {"Content-Length": "5000"}))
    dest = tmp_path / "salida.bin"

    with pytest.raises(web.WebError):
        web.fetch_to_file("https://example.com/f", dest)

    assert not dest.exists()
    assert not (tmp_path / "salida.bin.part").exists()


def test_fetch_to_file_http_error_removes_part(monkeypatch, tmp_path):
    url = "https://example.com/falta"
    _install(monkeypatch, lambda: urllib.error.HTTPError(url, 404, "Not Found", {}, None))
    dest = tmp_path / "salida.bin"

    with pytest.raises(web.WebError, match="HTTP 404"):
        web.fetch_to_file(url, dest)

    assert not dest.exists()
    assert not (tmp_path / "salida.bin.part").exists()


def test_fetch_text_wraps_http_error(monkeypatch):
    url = "https://example.com/falta"
    _install(monkeypatch, lambda: urllib.error.HTTPError(url, 404, "Not Found", {}, None))

    with pytest.raises(web.WebError) as excinfo:
        web.fetch_text(url)

    assert "HTTP 404" in str(excinfo.value)
    assert url in str(excinfo.value)


def test_fetch_text_wraps_url_error(monkeypatch):
    _install(monkeypatch, lambda: urllib.error.URLError("sin red"))

    with pytest.raises(web.WebError):
        web.fetch_text("https://example.com/x")


def test_fetch_to_file_creates_missing_parent(monkeypatch, tmp_path):
    _install(monkeypatch, lambda: _FakeResponse(b"datos", {"Content-Length": "5"}))
    dest = tmp_path / "sub" / "carpeta" / "salida.bin"

    result = web.fetch_to_file("https://example.com/f", dest)

    assert result == dest
    assert dest.read_bytes() == b"datos"


class _Completed:
    """Doble del `CompletedProcess` de `subprocess.run`."""

    def __init__(self, returncode: int, stdout: bytes = b"", stderr: bytes = b"") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _install_run(monkeypatch, result, *, curl: Path) -> dict:
    """Sustituye `subprocess.run` y `CURL_EXE`; guarda los argumentos."""
    monkeypatch.setattr(web, "CURL_EXE", str(curl))
    captured: dict = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return result

    monkeypatch.setattr(web.subprocess, "run", fake_run)
    return captured


def test_fetch_text_curl_builds_arguments_in_order(monkeypatch, tmp_path):
    curl = tmp_path / "curl.exe"
    curl.write_bytes(b"")
    captured = _install_run(monkeypatch, _Completed(0), curl=curl)

    web.fetch_text_curl("https://example.com/pagina", timeout=7)

    args = captured["args"]
    assert args[0] == str(curl)
    assert args[-1] == "https://example.com/pagina"
    for flag in ("-sS", "-L", "--fail", "--compressed"):
        assert flag in args
    assert args[args.index("-A") + 1] == web.USER_AGENT
    assert args[args.index("--max-time") + 1] == "7"
    assert "Accept-Language" in args[args.index("-H") + 1]
    assert captured["kwargs"]["capture_output"] is True
    assert captured["kwargs"]["creationflags"] == proc.creation_flags()


def test_fetch_text_curl_decodes_utf8(monkeypatch, tmp_path):
    curl = tmp_path / "curl.exe"
    curl.write_bytes(b"")
    body = "canción".encode("utf-8")
    _install_run(monkeypatch, _Completed(0, stdout=body), curl=curl)

    assert web.fetch_text_curl("https://example.com/pagina") == "canción"


def test_fetch_text_curl_nonzero_exit_raises(monkeypatch, tmp_path):
    curl = tmp_path / "curl.exe"
    curl.write_bytes(b"")
    url = "https://example.com/pagina"
    _install_run(monkeypatch, _Completed(6, stderr=b"no such host"), curl=curl)

    with pytest.raises(web.WebError) as excinfo:
        web.fetch_text_curl(url)

    assert url in str(excinfo.value)
    assert "no such host" in str(excinfo.value)


def test_fetch_text_curl_nonzero_exit_without_stderr_names_code(monkeypatch, tmp_path):
    curl = tmp_path / "curl.exe"
    curl.write_bytes(b"")
    url = "https://example.com/pagina"
    _install_run(monkeypatch, _Completed(6), curl=curl)

    with pytest.raises(web.WebError) as excinfo:
        web.fetch_text_curl(url)

    assert "código de salida 6" in str(excinfo.value)


def test_fetch_text_curl_missing_raises(monkeypatch):
    monkeypatch.setattr(web, "CURL_EXE", r"C:\no\existe\curl.exe")
    monkeypatch.setattr(web.shutil, "which", lambda name: None)

    with pytest.raises(web.WebError) as excinfo:
        web.fetch_text_curl("https://example.com/pagina")

    assert str(excinfo.value) == (
        "No se encuentra curl.exe; hace falta para leer páginas de Bandcamp "
        "(viene con Windows 10/11)."
    )


def test_post_json_curl_builds_arguments(monkeypatch, tmp_path):
    curl = tmp_path / "curl.exe"
    curl.write_bytes(b"")
    captured = _install_run(monkeypatch, _Completed(0), curl=curl)

    web.post_json_curl("https://example.com/api", {"a": 1}, timeout=7)

    args = captured["args"]
    assert args[0] == str(curl)
    assert args[-1] == "https://example.com/api"
    assert "-L" not in args
    for flag in ("-sS", "--fail", "--compressed"):
        assert flag in args
    assert args[args.index("-A") + 1] == web.USER_AGENT
    assert args[args.index("--max-time") + 1] == "7"
    headers = [args[i + 1] for i, value in enumerate(args) if value == "-H"]
    assert any("Accept-Language" in header for header in headers)
    assert "Content-Type: application/json" in headers
    assert args[args.index("--data-binary") + 1] == "@-"
    assert captured["kwargs"]["creationflags"] == proc.creation_flags()


def test_post_json_curl_sends_utf8_body(monkeypatch, tmp_path):
    curl = tmp_path / "curl.exe"
    curl.write_bytes(b"")
    payload = {"cancion": "canción"}
    captured = _install_run(monkeypatch, _Completed(0), curl=curl)

    web.post_json_curl("https://example.com/api", payload)

    assert captured["kwargs"]["input"] == json.dumps(payload).encode("utf-8")


def test_post_json_curl_decodes_utf8(monkeypatch, tmp_path):
    curl = tmp_path / "curl.exe"
    curl.write_bytes(b"")
    body = "canción".encode("utf-8")
    _install_run(monkeypatch, _Completed(0, stdout=body), curl=curl)

    assert web.post_json_curl("https://example.com/api", {}) == "canción"


def test_post_json_curl_nonzero_exit_raises(monkeypatch, tmp_path):
    curl = tmp_path / "curl.exe"
    curl.write_bytes(b"")
    url = "https://example.com/api"
    _install_run(monkeypatch, _Completed(22, stderr=b"HTTP 500"), curl=curl)

    with pytest.raises(web.WebError) as excinfo:
        web.post_json_curl(url, {})

    assert url in str(excinfo.value)
    assert "HTTP 500" in str(excinfo.value)


def test_post_json_curl_nonzero_exit_without_stderr_names_code(monkeypatch, tmp_path):
    curl = tmp_path / "curl.exe"
    curl.write_bytes(b"")
    url = "https://example.com/api"
    _install_run(monkeypatch, _Completed(22), curl=curl)

    with pytest.raises(web.WebError) as excinfo:
        web.post_json_curl(url, {})

    assert "código de salida 22" in str(excinfo.value)


def test_post_json_curl_missing_raises(monkeypatch):
    monkeypatch.setattr(web, "CURL_EXE", r"C:\no\existe\curl.exe")
    monkeypatch.setattr(web.shutil, "which", lambda name: None)

    with pytest.raises(web.WebError) as excinfo:
        web.post_json_curl("https://example.com/api", {})

    assert str(excinfo.value) == (
        "No se encuentra curl.exe; hace falta para leer páginas de Bandcamp "
        "(viene con Windows 10/11)."
    )


# --- Ampliación: cabeceras en fetch_text ----------------------------------


def test_fetch_text_adds_headers_to_the_usual_ones(monkeypatch):
    captured = _install(monkeypatch, lambda: _FakeResponse(b"hola"))

    text = web.fetch_text(
        "https://example.com/x", headers={"Accept": "application/json"}
    )

    request = captured["request"]
    assert text == "hola"
    assert request.get_header("Accept") == "application/json"
    assert request.get_header("User-agent") == web.USER_AGENT
    assert request.get_header("Accept-language")


def test_fetch_text_headers_override_the_usual_ones(monkeypatch):
    captured = _install(monkeypatch, lambda: _FakeResponse(b"hola"))

    web.fetch_text("https://example.com/x", headers={"User-Agent": "otro"})

    assert captured["request"].get_header("User-agent") == "otro"


def test_fetch_text_without_headers_keeps_the_usual_ones(monkeypatch):
    captured = _install(monkeypatch, lambda: _FakeResponse(b"hola"))

    web.fetch_text("https://example.com/x")

    assert captured["request"].get_header("User-agent") == web.USER_AGENT
    assert captured["request"].get_header("Authorization") is None


def test_fetch_text_error_message_hides_header_values(monkeypatch):
    _install(monkeypatch, lambda: urllib.error.URLError("sin conexión"))

    with pytest.raises(web.WebError) as excinfo:
        web.fetch_text(
            "https://example.com/x", headers={"Authorization": "Bearer secreto"}
        )

    assert "secreto" not in str(excinfo.value)
