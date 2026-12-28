"""Ejecución de subprocesos con salida en streaming, cancelación y timeout."""

import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence


@dataclass(frozen=True)
class ProcessResult:
    """Resultado inmutable de un subproceso: código de salida y salidas."""

    returncode: int
    stdout: str
    stderr: str


class ProcessTimeoutError(Exception):
    """El subproceso superó el tiempo máximo y fue terminado."""


def creation_flags() -> int:
    """Flags de creación: en Windows evita que se abra una consola hija.

    El exe es ``--windowed`` (sin consola propia); sin este flag, yt-dlp, ffmpeg
    y ffprobe abrirían cada uno su ventana de consola.
    """
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


TASKKILL_TIMEOUT = 10.0  # segundos que se espera a taskkill antes de rendirse


def terminate_tree(process: subprocess.Popen) -> None:
    """Termina ``process`` y todos sus descendientes.

    yt-dlp.exe es un ejecutable empaquetado que arranca un segundo proceso (el
    que de verdad descarga y lanza ffmpeg). ``terminate()`` solo mata al
    primero y el hijo seguiría bajando la lista entera; ``taskkill /T`` baja
    el árbol completo. Fuera de Windows basta con ``terminate()``.
    """
    if sys.platform != "win32":
        process.terminate()
        return
    try:
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=TASKKILL_TIMEOUT,
            creationflags=creation_flags(),
        )
    finally:
        # Si taskkill no pudo (o el proceso ya había salido), al menos el padre.
        if process.poll() is None:
            process.kill()


def _read_stdout(stream, on_line: Callable[[str], None] | None, sink: list[str]) -> None:
    """Consume stdout línea a línea, acumulando y notificando cada línea."""
    for raw in stream:
        line = raw.rstrip("\r\n")
        sink.append(line)
        if on_line is not None:
            on_line(line)


def _read_stderr(stream, sink: list[str]) -> None:
    """Consume stderr completo y lo acumula."""
    for raw in stream:
        sink.append(raw)


def run_streaming(
    args: Sequence[str],
    *,
    on_line: Callable[[str], None] | None = None,
    cancel: threading.Event | None = None,
    timeout: float | None = None,
    cwd: Path | None = None,
) -> ProcessResult:
    """Ejecuta ``args`` sin shell leyendo stdout línea a línea.

    Llama a ``on_line`` con cada línea sin el salto, acumula stderr y espera al
    proceso. Si ``cancel`` se activa, termina el proceso sin lanzar excepción.
    Si ``timeout`` expira, termina el proceso y lanza ``ProcessTimeoutError``.
    """
    try:
        process = subprocess.Popen(
            list(args),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            # yt-dlp/ffprobe emiten UTF-8; sin fijarlo, Windows decodifica con la
            # página ANSI (cp1252) y las rutas con acentos o barras tipográficas
            # dejan de coincidir con el fichero real.
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
            creationflags=creation_flags(),
        )
    except FileNotFoundError as exc:
        raise FileNotFoundError(
            f"No se encontró «{args[0]}»: joseante lo instala solo al arrancar; "
            "si falló, mira la bitácora y reinicia joseante."
        ) from exc

    stdout_lines: list[str] = []
    stderr_lines: list[str] = []

    stdout_thread = threading.Thread(
        target=_read_stdout, args=(process.stdout, on_line, stdout_lines), daemon=True
    )
    stderr_thread = threading.Thread(
        target=_read_stderr, args=(process.stderr, stderr_lines), daemon=True
    )
    stdout_thread.start()
    stderr_thread.start()

    deadline = time.monotonic() + timeout if timeout is not None else None
    timed_out = False

    while True:
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            timed_out = True
            terminate_tree(process)
            break
        # Con cancelación hay que despertar para comprobarla; sin ella se espera
        # de una vez hasta el timeout (o indefinidamente si no hay timeout).
        wait_timeout = remaining
        if cancel is not None:
            wait_timeout = min(0.05, remaining) if remaining is not None else 0.05
        try:
            process.wait(timeout=wait_timeout)
            break
        except subprocess.TimeoutExpired:
            if cancel is not None and cancel.is_set():
                terminate_tree(process)
                break

    process.wait()
    stdout_thread.join()
    stderr_thread.join()

    if timed_out:
        detail = "".join(stderr_lines).strip()
        message = f"tiempo máximo superado para «{args[0]}» tras {timeout} s"
        if detail:
            message += f". Últimas líneas de stderr: {detail}"
        raise ProcessTimeoutError(message)

    return ProcessResult(
        returncode=process.returncode,
        stdout="\n".join(stdout_lines),
        stderr="".join(stderr_lines),
    )
