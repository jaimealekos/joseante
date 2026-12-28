"""Pruebas del módulo main: argumentos, registro y arranque de la GUI."""

import sys
from pathlib import Path

import pytest

from joseante import config as config_module
from joseante import instance, main as main_module, protocol, tools, updater, webui
from joseante.config import Config, ConfigError


class FakeInstance:
    """Doble del servidor de instancia única que no abre ningún puerto."""

    def __init__(self):
        self.port = instance.DEFAULT_PORT
        self.listening = False
        self.closed = False
        self.on_url = None

    def listen(self, on_url):
        self.listening = True
        self.on_url = on_url

    def close(self):
        self.closed = True


@pytest.fixture
def entorno(monkeypatch, tmp_path):
    """Aísla main de disco, registro y GUI; registra llamadas y su orden."""
    app_config = Config(
        output_dir=tmp_path / "descargas",
        cookies_file=tmp_path / "cookies.txt",
    )
    config_path = tmp_path / "config.ini"
    calls = {"order": [], "sent": [], "acquire_ok": True}
    single = FakeInstance()

    def fake_load_config():
        return app_config

    def fake_run_gui(url, cfg, path, url_queue=None):
        calls["order"].append("gui")
        calls["gui"] = (url, cfg, path, url_queue)
        return 0

    def fake_register(executable, extra_args=()):
        calls["order"].append("register")
        calls["register"] = (executable, list(extra_args))

    def fake_prepend(folder):
        calls["order"].append("path")
        calls["prepend"] = folder

    def fake_acquire(port=instance.DEFAULT_PORT):
        calls["order"].append("acquire")
        return single if calls["acquire_ok"] else None

    def fake_send_url(url, port=instance.DEFAULT_PORT):
        calls["sent"].append(url)
        return True

    monkeypatch.setattr(config_module, "load_config", fake_load_config)
    monkeypatch.setattr(config_module, "data_dir", lambda: tmp_path / "datos")
    monkeypatch.setattr(config_module, "default_config_path", lambda: config_path)
    monkeypatch.setattr(webui, "run_gui", fake_run_gui)
    monkeypatch.setattr(protocol, "register", fake_register)
    monkeypatch.setattr(tools, "prepend_to_path", fake_prepend)
    monkeypatch.setattr(instance, "acquire", fake_acquire)
    monkeypatch.setattr(instance, "send_url", fake_send_url)

    calls["config"] = app_config
    calls["config_path"] = config_path
    calls["single"] = single
    return calls


def test_url_directa_se_pasa_a_la_gui(entorno):
    """Una URL http abre la GUI con esa URL y devuelve 0."""
    assert main_module.main(["https://youtu.be/x"]) == 0
    assert entorno["gui"][0] == "https://youtu.be/x"


def test_url_ytdlp_se_decodifica(entorno):
    """El esquema ytdlp:// se decodifica antes de la GUI."""
    assert main_module.main(["ytdlp://https%3A%2F%2Fyoutu.be%2Fx"]) == 0
    assert entorno["gui"][0] == "https://youtu.be/x"


def test_sin_argumentos_abre_gui_vacia(entorno):
    """Sin argumentos la GUI arranca sin URL inicial."""
    assert main_module.main([]) == 0
    assert entorno["gui"][0] == ""


def test_register_no_abre_la_gui(entorno):
    """--register registra el protocolo y no abre la GUI."""
    assert main_module.main(["--register"]) == 0
    assert entorno["register"] == (Path(sys.executable), ["-m", "joseante"])
    assert "gui" not in entorno
    assert "ensure" not in entorno


def test_flag_desconocido_devuelve_2(entorno, capsys):
    """Un flag desconocido muestra el uso y devuelve 2."""
    assert main_module.main(["--desconocido"]) == 2
    assert "gui" not in entorno
    assert "Uso:" in capsys.readouterr().err


def test_prepend_path_antes_de_la_gui(entorno):
    """El PATH apunta a la carpeta de datos antes de abrir la GUI."""
    main_module.main([])
    assert entorno["order"] == ["path", "acquire", "gui"]
    assert entorno["prepend"] == config_module.data_dir()


def test_bookmarklet_is_the_one_in_the_readme():
    """El texto del marcador que enseña la bienvenida es el de README.md."""
    line = next(
        line
        for line in (Path(__file__).resolve().parents[2] / "README.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("javascript:")
    )
    assert protocol.BOOKMARKLET == line


def test_config_error_devuelve_1(entorno, monkeypatch, capsys):
    """Un ConfigError se informa por stderr y no se propaga."""

    def blow_up():
        raise ConfigError("config rota")

    monkeypatch.setattr(config_module, "load_config", blow_up)

    assert main_module.main(["https://youtu.be/x"]) == 1
    assert "gui" not in entorno
    assert "config rota" in capsys.readouterr().err


def test_varios_no_flag_usa_el_primero_y_avisa(entorno, capsys):
    """Más de un argumento no-flag: se usa el primero y se avisa por stderr."""
    assert main_module.main(["https://youtu.be/uno", "https://youtu.be/dos"]) == 0
    assert entorno["gui"][0] == "https://youtu.be/uno"
    assert "dos" in capsys.readouterr().err


def test_fallo_registro_devuelve_1(entorno, monkeypatch, capsys):
    """Un fallo de registro informa y devuelve 1."""

    def fallo(executable, extra_args=()):
        raise protocol.ProtocolError("sin permisos")

    monkeypatch.setattr(protocol, "register", fallo)

    assert main_module.main(["--register"]) == 1
    assert "sin permisos" in capsys.readouterr().err


def test_no_actualiza_yt_dlp_al_arrancar(entorno, monkeypatch):
    """`ensure_tools` cubre la actualización; main ya no la lanza."""

    def no_llamar(*_args, **_kwargs):
        raise AssertionError("main no debe llamar a updater.update_if_needed")

    monkeypatch.setattr(updater, "update_if_needed", no_llamar)

    assert main_module.main([]) == 0
    assert "gui" in entorno


def test_arranque_sin_errores_no_escribe_stderr(entorno, capsys):
    """Un arranque normal no escribe nada en stderr."""
    assert main_module.main([]) == 0
    assert capsys.readouterr().err == ""


def test_fallo_al_arrancar_gui_devuelve_1(entorno, monkeypatch, capsys):
    """Un error de arranque de la GUI se informa y devuelve 1."""

    def fallo(url, cfg, path, url_queue=None):
        raise RuntimeError("sin display")

    monkeypatch.setattr(webui, "run_gui", fallo)

    assert main_module.main([]) == 1
    assert "sin display" in capsys.readouterr().err


def test_tiene_guard_de_arranque():
    """El fichero termina con el guard que exige PyInstaller."""
    codigo = Path(main_module.__file__).read_text(encoding="utf-8")
    assert 'if __name__ == "__main__":' in codigo
    assert "raise SystemExit(main())" in codigo


def test_primera_instancia_escucha_y_cierra(entorno):
    """La primera instancia se queda el puerto, escucha y lo cierra al salir."""
    assert main_module.main([]) == 0
    assert entorno["single"].listening is True
    assert entorno["single"].closed is True


def test_segunda_instancia_envia_url_y_no_abre_gui(entorno):
    """Con otra instancia viva, se entrega la URL y no se abre ventana."""
    entorno["acquire_ok"] = False

    assert main_module.main(["https://youtu.be/x"]) == 0

    assert entorno["sent"] == ["https://youtu.be/x"]
    assert "gui" not in entorno
    assert "update" not in entorno["order"]


def test_segunda_instancia_sin_url_no_envia_nada(entorno):
    """Sin URL no hay nada que entregar: sale en silencio."""
    entorno["acquire_ok"] = False

    assert main_module.main([]) == 0

    assert entorno["sent"] == []
    assert "gui" not in entorno


def test_segunda_instancia_decodifica_el_protocolo(entorno):
    """La URL ytdlp:// se decodifica antes de entregarla a la instancia viva."""
    entorno["acquire_ok"] = False

    assert main_module.main(["ytdlp://https%3A%2F%2Fyoutu.be%2Fx"]) == 0

    assert entorno["sent"] == ["https://youtu.be/x"]


def test_segunda_instancia_avisa_si_no_acepta(entorno, monkeypatch, capsys):
    """Si la instancia viva no acepta la URL, se avisa por stderr."""
    entorno["acquire_ok"] = False
    monkeypatch.setattr(
        instance, "send_url", lambda url, port=instance.DEFAULT_PORT: False
    )

    assert main_module.main(["https://youtu.be/x"]) == 0

    assert "no aceptó la URL" in capsys.readouterr().err


def test_gui_recibe_la_cola_de_urls(entorno):
    """La GUI recibe la cola por la que llegan las URLs de nuevos lanzamientos."""
    import queue

    assert main_module.main([]) == 0
    assert isinstance(entorno["gui"][3], queue.Queue)
