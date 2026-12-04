"""Pruebas del módulo instance (instancia única por socket local)."""

import socket
import threading
import time
import urllib.parse

import pytest

from joseante import instance
from joseante.instance import InstanceError


def free_port() -> int:
    """Reserva un puerto efímero y lo libera para usarlo en la prueba."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_configured_port_is_the_default_unless_the_test_variable_is_set(monkeypatch):
    monkeypatch.delenv(instance.PORT_ENV, raising=False)
    assert instance.configured_port() == instance.DEFAULT_PORT

    monkeypatch.setenv(instance.PORT_ENV, "50123")
    assert instance.configured_port() == 50123


def test_acquire_returns_instance_then_second_is_none():
    port = free_port()
    first = instance.acquire(port)
    assert first is not None
    assert first.port == port
    try:
        assert instance.acquire(port) is None
    finally:
        first.close()


def test_send_url_is_delivered_to_listener():
    port = free_port()
    single = instance.acquire(port)
    assert single is not None
    received = []
    done = threading.Event()

    def on_url(url):
        received.append(url)
        done.set()

    single.listen(on_url)
    try:
        assert instance.send_url("https://youtu.be/x", port) is True
        assert done.wait(3.0)
    finally:
        single.close()

    assert received == ["https://youtu.be/x"]


def test_send_url_without_instance_returns_false():
    port = free_port()

    assert instance.send_url("https://youtu.be/x", port) is False


def test_send_url_empty_returns_false():
    port = free_port()

    assert instance.send_url("", port) is False


def test_close_frees_the_port_for_a_new_instance():
    port = free_port()
    first = instance.acquire(port)
    assert first is not None
    first.close()

    second = instance.acquire(port)

    assert second is not None
    second.close()


def test_listen_twice_raises():
    port = free_port()
    single = instance.acquire(port)
    assert single is not None
    try:
        single.listen(lambda url: None)
        with pytest.raises(InstanceError):
            single.listen(lambda url: None)
    finally:
        single.close()


class _Listener:
    """Instancia en un puerto libre que acumula las URLs recibidas."""

    def __init__(self):
        self.port = free_port()
        self.single = instance.acquire(self.port)
        assert self.single is not None
        self.received = []
        self.single.listen(self.received.append)

    def request(self, raw: bytes) -> bytes:
        """Envía una petición HTTP cruda y devuelve la respuesta completa."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=3.0) as conn:
            conn.sendall(raw)
            data = b""
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    return data
                data += chunk

    def wait_for(self, count: int) -> None:
        deadline = time.monotonic() + 3.0
        while len(self.received) < count and time.monotonic() < deadline:
            time.sleep(0.01)


@pytest.fixture
def listener():
    server = _Listener()
    yield server
    server.single.close()


def test_http_get_add_delivers_url_with_query_and_accents(listener):
    url = "https://www.youtube.com/watch?v=abc&list=L&t=10&q=canción"
    target = urllib.parse.quote(url, safe="")

    response = listener.request(
        f"GET /add?url={target} HTTP/1.1\r\nHost: x\r\n\r\n".encode("ascii")
    )
    listener.wait_for(1)

    assert response.startswith(b"HTTP/1.1 204 No Content")
    assert b"Access-Control-Allow-Origin: *" in response
    assert b"Access-Control-Allow-Private-Network: true" in response
    assert listener.received == [url]


def test_http_options_answers_204_without_callback(listener):
    response = listener.request(b"OPTIONS /add HTTP/1.1\r\nHost: x\r\n\r\n")
    time.sleep(0.1)

    assert response.startswith(b"HTTP/1.1 204 No Content")
    assert b"Access-Control-Allow-Methods: GET, OPTIONS" in response
    assert b"Access-Control-Allow-Headers: *" in response
    assert listener.received == []


def test_http_other_path_answers_404_without_callback(listener):
    response = listener.request(b"GET /otra?url=x HTTP/1.1\r\nHost: x\r\n\r\n")
    time.sleep(0.1)

    assert response.startswith(b"HTTP/1.1 404 Not Found")
    assert listener.received == []


def test_http_add_without_url_answers_400_without_callback(listener):
    response = listener.request(b"GET /add HTTP/1.1\r\nHost: x\r\n\r\n")
    time.sleep(0.1)

    assert response.startswith(b"HTTP/1.1 400 Bad Request")
    assert listener.received == []


def test_http_head_over_limit_answers_400(listener):
    raw = b"GET /add?url=" + b"a" * (instance._MAX_HTTP_SIZE + 100)

    response = listener.request(raw)

    assert response.startswith(b"HTTP/1.1 400 Bad Request")
    assert listener.received == []


def test_raw_send_url_still_works_alongside_http(listener):
    assert instance.send_url("https://youtu.be/x", listener.port) is True
    listener.wait_for(1)

    assert listener.received == ["https://youtu.be/x"]


def test_silent_client_does_not_block_next_connections(listener, monkeypatch):
    monkeypatch.setattr(instance, "_TIMEOUT", 0.3)
    silent = socket.create_connection(("127.0.0.1", listener.port), timeout=3.0)
    try:
        assert instance.send_url("https://youtu.be/y", listener.port) is True
        listener.wait_for(1)
    finally:
        silent.close()

    assert listener.received == ["https://youtu.be/y"]
