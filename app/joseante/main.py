"""Punto de entrada: parsea argumentos, registra el protocolo y arranca la GUI."""

import queue
import sys
from pathlib import Path
from typing import Sequence

from joseante import config, instance, protocol, tools, webui

REGISTER_FLAG = "--register"

_USAGE = f"Uso: joseante [URL] | joseante {REGISTER_FLAG}"


def _register() -> int:
    """Registra el protocolo `ytdlp://`; no toca accesos directos."""
    try:
        protocol.register(Path(sys.executable), protocol.register_extra_args())
    except protocol.ProtocolError as exc:
        print(f"Error al registrar el protocolo: {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Punto de entrada; devuelve el código de salida del proceso."""
    args = list(sys.argv[1:] if argv is None else argv)

    tools.prepend_to_path(config.data_dir())

    try:
        app_config = config.load_config()
    except config.ConfigError as exc:
        print(f"Error de configuración: {exc}", file=sys.stderr)
        return 1
    config_path = config.default_config_path()

    if REGISTER_FLAG in args:
        return _register()

    unknown = [arg for arg in args if arg.startswith("-")]
    if unknown:
        print(f"Opción no reconocida: {unknown[0]}", file=sys.stderr)
        print(_USAGE, file=sys.stderr)
        return 2

    if not args:
        initial_url = ""
    else:
        if len(args) > 1:
            print(
                f"Se ignoran los argumentos adicionales: {' '.join(args[1:])}",
                file=sys.stderr,
            )
        try:
            initial_url = protocol.parse_argument(args[0])
        except protocol.ProtocolError as exc:
            print(f"Error en la URL: {exc}", file=sys.stderr)
            return 1

    # Instancia única: el primer proceso se queda el puerto y escucha; los
    # lanzamientos posteriores le entregan la URL y terminan sin abrir ventana.
    url_queue: queue.Queue[str] = queue.Queue()
    port = instance.configured_port()
    single = instance.acquire(port)
    if single is None:
        if initial_url and not instance.send_url(initial_url, port):
            print(
                "Aviso: hay otra instancia pero no aceptó la URL.",
                file=sys.stderr,
            )
        return 0
    single.listen(url_queue.put)

    try:
        try:
            return webui.run_gui(initial_url, app_config, config_path, url_queue)
        except Exception as exc:  # Un error de arranque se informa y devuelve 1.
            print(f"Error al arrancar la interfaz: {exc}", file=sys.stderr)
            return 1
    finally:
        single.close()


if __name__ == "__main__":
    raise SystemExit(main())
