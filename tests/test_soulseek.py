"""Pruebas del cliente del puente de Soulseek, contra un puente falso y sin red."""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from joseante import proc, soulseek
from joseante.soulseek import (
    BRIDGE_NAME,
    CONNECT_TIMEOUT_SECONDS,
    QUALITY_FLAC_PREFERRED,
    SEARCH_WINDOW_SECONDS,
    SEARCHES_PER_WINDOW,
    SearchLimiter,
    SoulseekClient,
    SoulseekError,
    SoulseekSettings,
    find_bridge,
    test_account as account_check,
)

FAKE_BRIDGE = Path(__file__).with_name("fake_slsk_bridge.py")
PASSWORD = "clave-muy-secreta"
SETTINGS = SoulseekSettings(user="yo", password=PASSWORD)
TEST_TIMEOUT = 10.0  # segundos; evita que un fallo deje colgada la suite


class FakeTime:
    """Reloj y sueño falsos: dormir solo adelanta el reloj."""

    def __init__(self):
        self.now = 0.0
        self.slept = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.slept += seconds


def _limiter(fake, limit=2, window=100.0):
    return SearchLimiter(limit=limit, window=window, clock=fake.clock, sleep=fake.sleep)


class RecordingLimiter:
    """Limitador que anota sus llamadas sin esperar nunca."""

    def __init__(self):
        self.calls = []

    def acquire(self, cancel=None):
        self.calls.append("acquire")

    def charge(self, extra):
        self.calls.append(("charge", extra))


@pytest.fixture
def log_path(tmp_path):
    return tmp_path / "registro.jsonl"


@pytest.fixture
def spawned(monkeypatch):
    """Anota los argumentos y el objeto de cada proceso lanzado."""
    real_popen = subprocess.Popen
    calls = []

    def spy(args, **kwargs):
        process = real_popen(args, **kwargs)
        calls.append((args, kwargs, process))
        return process

    monkeypatch.setattr(soulseek.subprocess, "Popen", spy)
    return calls


@pytest.fixture
def make_client(log_path):
    """Fábrica de clientes contra el puente falso; los cierra al acabar."""
    clients = []

    def factory(scenario="normal", **kwargs):
        command = [sys.executable, str(FAKE_BRIDGE), scenario, str(log_path)]
        client = SoulseekClient(SETTINGS, command=command, **kwargs)
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.close()


def _log(log_path):
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]


def _ops(log_path, op):
    return [entry for entry in _log(log_path) if entry["op"] == op]


def _wait_until(condition):
    deadline = time.monotonic() + TEST_TIMEOUT
    while not condition():
        assert time.monotonic() < deadline, "la condición no se cumplió a tiempo"
        time.sleep(0.01)


def _run_in_thread(function):
    """Lanza `function` en un hilo y devuelve (hilo, resultado o excepción capturada)."""
    outcome = {}

    def target():
        try:
            outcome["value"] = function()
        except SoulseekError as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, outcome


# --- SearchLimiter ---


def test_constantes_del_limite():
    assert SEARCHES_PER_WINDOW == 34
    assert SEARCH_WINDOW_SECONDS == 220.0
    assert CONNECT_TIMEOUT_SECONDS == 30


def test_limiter_tercera_acquire_espera_a_que_caduque_la_ventana():
    fake = FakeTime()
    limiter = _limiter(fake)
    limiter.acquire()
    limiter.acquire()
    assert fake.slept == 0
    limiter.acquire()
    assert fake.slept == pytest.approx(100.0)


def test_limiter_solo_espera_lo_que_falta_de_ventana():
    fake = FakeTime()
    limiter = _limiter(fake)
    limiter.acquire()
    fake.now = 60.0
    limiter.acquire()
    limiter.acquire()
    assert fake.slept == pytest.approx(40.0)


def test_limiter_charge_adelanta_la_espera():
    fake = FakeTime()
    limiter = _limiter(fake)
    limiter.acquire()
    limiter.charge(1)
    limiter.acquire()
    assert fake.slept == pytest.approx(100.0)


def test_limiter_charge_sin_extra_no_cuenta():
    fake = FakeTime()
    limiter = _limiter(fake)
    limiter.charge(0)
    limiter.charge(-1)
    limiter.acquire()
    limiter.acquire()
    assert fake.slept == 0


def test_limiter_cancel_interrumpe_la_espera():
    fake = FakeTime()
    cancel = threading.Event()

    def sleep_and_cancel(seconds):
        fake.sleep(seconds)
        cancel.set()

    limiter = SearchLimiter(limit=1, window=100.0, clock=fake.clock, sleep=sleep_and_cancel)
    limiter.acquire(cancel)
    with pytest.raises(SoulseekError) as info:
        limiter.acquire(cancel)
    assert info.value.code == "cancelled"
    assert fake.slept < 100.0


# --- connect y close ---


def test_connect_correcto_manda_cuenta_y_puerto(make_client, log_path):
    make_client().connect()
    request = _ops(log_path, "connect")[0]
    assert request["user"] == "yo"
    assert request["password"] == PASSWORD
    assert request["port"] == 2234
    assert request["timeout_s"] == CONNECT_TIMEOUT_SECONDS


def test_connect_idempotente_no_reabre_el_proceso(make_client, log_path):
    client = make_client()
    client.connect()
    client.connect()
    assert len(_ops(log_path, "start")) == 1
    assert len(_ops(log_path, "connect")) == 1


def test_connect_recuerda_credentials_sin_reabrir(make_client, log_path):
    client = make_client("credentials")
    for _ in range(2):
        with pytest.raises(SoulseekError) as info:
            client.connect()
        assert info.value.code == "credentials"
    with pytest.raises(SoulseekError) as info:
        client.search("q", 1)
    assert info.value.code == "credentials"
    assert len(_ops(log_path, "start")) == 1


def test_connect_ejecutable_inexistente_da_no_bridge(tmp_path):
    client = SoulseekClient(SETTINGS, command=[str(tmp_path / "no-existe.exe")])
    with pytest.raises(SoulseekError) as info:
        client.connect()
    assert info.value.code == "no_bridge"
    client.close()


def test_proceso_sin_ventana_y_tuberias_utf8(make_client, spawned):
    make_client().connect()
    kwargs = spawned[0][1]
    assert kwargs["creationflags"] == proc.creation_flags()
    assert kwargs["encoding"] == "utf-8"


def test_close_manda_quit_y_el_proceso_termina(make_client, log_path, spawned):
    client = make_client()
    client.connect()
    client.close()
    assert len(_ops(log_path, "quit")) == 1
    assert spawned[0][2].poll() == 0


def test_close_mata_el_proceso_que_ignora_quit(make_client, spawned, monkeypatch):
    monkeypatch.setattr(soulseek, "_CLOSE_WAIT_SECONDS", 0.2)
    client = make_client("noquit")
    client.connect()
    client.close()
    assert spawned[0][2].poll() not in (None, 0)


def test_close_doble_y_sin_conectar_no_lanzan(make_client):
    client = make_client()
    client.close()
    client.connect()
    client.close()
    client.close()


def test_connect_tras_close_arranca_otro_proceso(make_client, log_path):
    client = make_client()
    client.connect()
    client.close()
    client.connect()
    assert len(_ops(log_path, "start")) == 2


# --- search ---


def test_search_devuelve_resultado_y_manda_parametros(make_client, log_path):
    expected = [{"disco": 1, "numero": 1, "titulo": "t", "duracion": 0}]
    result = make_client().search("Ñu café", 12, expected=expected)
    assert result.responses == 1
    assert result.sent == ("Ñu café",)
    assert result.sources == ({"usuario": "u", "carpeta": "Ñu café"},)
    request = _ops(log_path, "search")[0]
    assert request["query"] == "Ñu café"
    assert request["seconds"] == 12
    assert request["variants"] is False
    assert request["quality"] == QUALITY_FLAC_PREFERRED
    assert request["expected"] == expected


def test_search_sin_expected_no_lo_manda(make_client, log_path):
    make_client().search("q", 1)
    assert "expected" not in _ops(log_path, "search")[0]


def test_search_es_perezosa_y_conecta_sola(make_client, log_path):
    make_client().search("q", 1)
    assert len(_ops(log_path, "connect")) == 1


def test_search_adquiere_antes_y_carga_variantes_despues(make_client):
    limiter = RecordingLimiter()
    result = make_client(limiter=limiter).search("q", 1, variants=True)
    assert len(result.sent) == 3
    assert limiter.calls == ["acquire", ("charge", 2)]


def test_dos_search_simultaneas_reciben_su_respuesta(make_client):
    client = make_client("swap")
    client.connect()
    first_thread, first = _run_in_thread(lambda: client.search("uno", 1))
    second_thread, second = _run_in_thread(lambda: client.search("dos", 1))
    first_thread.join(TEST_TIMEOUT)
    second_thread.join(TEST_TIMEOUT)
    assert first["value"].sent == ("uno",)
    assert second["value"].sent == ("dos",)


def test_search_busy_se_reintenta(make_client, log_path, monkeypatch):
    monkeypatch.setattr(soulseek, "_BUSY_RETRY_SECONDS", 0.01)
    result = make_client("busy2").search("q", 1)
    assert result.sent == ("q",)
    assert len(_ops(log_path, "search")) == 3


def test_search_busy_tres_reintentos_como_mucho(make_client, log_path, monkeypatch):
    monkeypatch.setattr(soulseek, "_BUSY_RETRY_SECONDS", 0.01)
    with pytest.raises(SoulseekError) as info:
        make_client("busyall").search("q", 1)
    assert info.value.code == "busy"
    assert len(_ops(log_path, "search")) == 4


def test_search_cancel_durante_la_espera_de_respuesta(make_client):
    client = make_client("silent")
    client.connect()
    cancel = threading.Event()
    thread, outcome = _run_in_thread(lambda: client.search("q", 1, cancel=cancel))
    time.sleep(0.05)
    cancel.set()
    thread.join(TEST_TIMEOUT)
    assert outcome["error"].code == "cancelled"


def test_search_cancelada_avisa_al_puente(make_client, log_path):
    client = make_client("silent")
    client.connect()
    cancel = threading.Event()
    thread, _outcome = _run_in_thread(lambda: client.search("q", 1, cancel=cancel))
    search_id = _wait_for_op(log_path, "search")["id"]
    cancel.set()
    thread.join(TEST_TIMEOUT)
    _wait_until(lambda: _ops(log_path, "cancel"))
    assert _ops(log_path, "cancel")[0]["target"] == search_id


def test_connect_cancelado_no_espera_ni_queda_recordado(make_client, log_path):
    client = make_client("silent_connect")
    cancel = threading.Event()
    thread, outcome = _run_in_thread(lambda: client.connect(cancel))
    _wait_for_op(log_path, "connect")
    cancel.set()
    thread.join(TEST_TIMEOUT)
    assert outcome["error"].code == "cancelled"
    assert client._failure is None


# --- Transfer ---


def test_transfer_recorre_progreso_y_resultado_correcto(make_client, log_path):
    transfer = make_client("gate").start_download("u", "@@x\\a.flac", Path("C:/w/001.flac"), 1000)
    _wait_until(lambda: transfer.state().bytes == 500)
    state = transfer.state()
    assert (state.phase, state.total, state.speed, state.place, state.wait) == (
        "en-curso",
        1000,
        100,
        2,
        "cola",
    )
    assert not transfer.finished()
    Path(str(log_path) + ".gate").touch()
    _wait_until(transfer.finished)
    assert transfer.result() == Path("C:/w/001.flac")
    request = _ops(log_path, "download")[0]
    assert request["user"] == "u"
    assert request["path"] == "@@x\\a.flac"
    assert request["local"] == "C:/w/001.flac"
    assert request["size"] == 1000


def test_transfer_estado_inicial_antes_del_primer_evento(make_client):
    transfer = make_client("die").start_download("u", "p", Path("C:/w/1.flac"), 77)
    state = transfer.state()
    assert (state.phase, state.bytes, state.total) == ("en-cola", 0, 77)


def test_transfer_error_lo_lanza_result(make_client):
    transfer = make_client("reject").start_download("u", "p", Path("C:/w/1.flac"), 1000)
    _wait_until(transfer.finished)
    with pytest.raises(SoulseekError) as info:
        transfer.result()
    assert info.value.code == "rejected"


def test_transfer_result_antes_de_terminar_es_error_de_uso(make_client):
    transfer = make_client("hold").start_download("u", "p", Path("C:/w/1.flac"), 1000)
    with pytest.raises(RuntimeError):
        transfer.result()


def test_transfer_cancel_envia_target_correcto(make_client, log_path):
    client = make_client("hold")
    transfer = client.start_download("u", "p", Path("C:/w/1.flac"), 1000)
    download_id = _wait_for_op(log_path, "download")["id"]
    transfer.cancel()
    _wait_until(transfer.finished)
    assert _ops(log_path, "cancel")[0]["target"] == download_id
    with pytest.raises(SoulseekError) as info:
        transfer.result()
    assert info.value.code == "cancelled"


def test_transfer_cancel_tras_terminar_no_envia_nada(make_client, log_path):
    transfer = make_client("reject").start_download("u", "p", Path("C:/w/1.flac"), 1000)
    _wait_until(transfer.finished)
    transfer.cancel()
    assert _ops(log_path, "cancel") == []


def _wait_for_op(log_path, op):
    _wait_until(lambda: log_path.exists() and _ops(log_path, op))
    return _ops(log_path, op)[0]


# --- muerte del puente ---


def test_puente_que_muere_pendientes_dan_bridge_died_con_stderr(make_client):
    client = make_client("die")
    client.connect()
    transfer = client.start_download("u", "p", Path("C:/w/1.flac"), 1000)
    with pytest.raises(SoulseekError) as info:
        client.search("q", 1)
    assert info.value.code == "bridge_died"
    assert "motor roto" in str(info.value)
    _wait_until(transfer.finished)
    with pytest.raises(SoulseekError) as download_info:
        transfer.result()
    assert download_info.value.code == "bridge_died"
    assert "motor roto" in str(download_info.value)


def test_tras_morir_el_puente_la_siguiente_orden_lo_rearranca(make_client, log_path):
    client = make_client("die")
    client.connect()
    client.start_download("u", "p", Path("C:/w/1.flac"), 1000)
    with pytest.raises(SoulseekError):
        client.search("q", 1)
    client.connect()
    assert len(_ops(log_path, "start")) == 2


# --- expulsión ---


def test_expulsado_llama_a_on_state_y_la_siguiente_orden_da_kicked(make_client):
    seen = []
    called = threading.Event()

    def on_state(state, error):
        seen.append((state, error))
        called.set()

    client = make_client("kick", on_state=on_state)
    client.connect()
    assert called.wait(TEST_TIMEOUT)
    assert seen[0][0] == "expulsado"
    with pytest.raises(SoulseekError) as info:
        client.search("q", 1)
    assert info.value.code == "kicked"
    assert "pulsa Conectar" not in str(info.value)
    with pytest.raises(SoulseekError) as download_info:
        client.start_download("u", "p", Path("C:/w/1.flac"), 1)
    assert download_info.value.code == "kicked"


def test_on_state_que_falla_no_rompe_el_lector(make_client):
    called = threading.Event()

    def on_state(state, error):
        called.set()
        raise ValueError("fallo del receptor")

    client = make_client("state", on_state=on_state)
    client.connect()
    assert called.wait(TEST_TIMEOUT)
    assert client.search("q", 1).sent == ("q",)


def test_otro_estado_avisa_pero_no_expulsa(make_client):
    seen = []
    called = threading.Event()

    def on_state(state, error):
        seen.append(state)
        called.set()

    client = make_client("state", on_state=on_state)
    client.connect()
    assert called.wait(TEST_TIMEOUT)
    assert seen == ["reconectando"]
    assert client.search("q", 1).sent == ("q",)


# --- find_bridge ---


@pytest.fixture
def frozen_exe(tmp_path, monkeypatch):
    """Simula el exe congelado en una carpeta vacía y sin nada en el PATH."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "joseante.exe"))
    monkeypatch.setattr(soulseek.shutil, "which", lambda name: None)
    return tmp_path


def test_find_bridge_sin_ejecutable_da_no_bridge(frozen_exe):
    with pytest.raises(SoulseekError) as info:
        find_bridge()
    assert info.value.code == "no_bridge"
    assert "go -C slskpuente build" in str(info.value)


def test_find_bridge_junto_al_exe(frozen_exe):
    bridge = frozen_exe / BRIDGE_NAME
    bridge.touch()
    assert find_bridge() == bridge


def test_find_bridge_en_desarrollo(tmp_path, monkeypatch):
    monkeypatch.setattr(soulseek, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(soulseek.shutil, "which", lambda name: None)
    bridge = tmp_path / "slskpuente" / BRIDGE_NAME
    bridge.parent.mkdir()
    bridge.touch()
    assert find_bridge() == bridge


def test_find_bridge_en_path(frozen_exe, monkeypatch):
    on_path = frozen_exe / "bin" / BRIDGE_NAME
    monkeypatch.setattr(soulseek.shutil, "which", lambda name: str(on_path))
    assert find_bridge() == on_path


# --- test_account ---


class StubClient:
    """Sustituye a `SoulseekClient` para ver qué hace `test_account`."""

    instances = []
    error = None

    def __init__(self, settings):
        self.settings = settings
        self.closed = False
        StubClient.instances.append(self)

    def connect(self):
        if StubClient.error is not None:
            raise StubClient.error

    def close(self):
        self.closed = True


def test_test_account_conecta_y_cierra(monkeypatch):
    monkeypatch.setattr(soulseek, "SoulseekClient", StubClient)
    monkeypatch.setattr(StubClient, "instances", [])
    account_check(SETTINGS)
    assert StubClient.instances[0].settings == SETTINGS
    assert StubClient.instances[0].closed


def test_test_account_cierra_tambien_si_falla(monkeypatch):
    monkeypatch.setattr(soulseek, "SoulseekClient", StubClient)
    monkeypatch.setattr(StubClient, "instances", [])
    monkeypatch.setattr(StubClient, "error", SoulseekError("credentials", "rechazada"))
    with pytest.raises(SoulseekError):
        account_check(SETTINGS)
    assert StubClient.instances[0].closed


# --- contraseña ---


def test_contrasena_fuera_de_repr():
    assert PASSWORD not in repr(SETTINGS)


def test_contrasena_fuera_de_los_argumentos_del_proceso(make_client, spawned):
    make_client().connect()
    args, kwargs, _ = spawned[0]
    assert PASSWORD not in " ".join(args)
    assert PASSWORD not in repr(kwargs)


def test_contrasena_fuera_de_los_errores(make_client):
    client = make_client("leak")
    with pytest.raises(SoulseekError) as info:
        client.connect()
    assert info.value.code == "bridge_died"
    assert "fallo con la clave" in str(info.value)
    assert PASSWORD not in str(info.value)


def test_soulseek_error_lleva_codigo_y_texto():
    error = SoulseekError("busy", "Demasiadas búsquedas.")
    assert error.code == "busy"
    assert str(error) == "Demasiadas búsquedas."
    assert SoulseekError("cancelled").code == "cancelled"
