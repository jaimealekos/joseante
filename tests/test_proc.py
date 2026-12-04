"""Pruebas del módulo proc."""

import sys
import threading
import time

import pytest

from joseante.proc import ProcessResult, ProcessTimeoutError, run_streaming


def test_streams_stdout_lines_and_collects_them():
    lines = []

    result = run_streaming(
        [sys.executable, "-c", "print('a');print('b')"],
        on_line=lines.append,
    )

    assert result.returncode == 0
    assert lines == ["a", "b"]
    assert "a" in result.stdout
    assert "b" in result.stdout


def test_returns_returncode_and_captures_stderr():
    result = run_streaming(
        [sys.executable, "-c", "import sys;print('e',file=sys.stderr);sys.exit(3)"]
    )

    assert result.returncode == 3
    assert "e" in result.stderr


def test_on_line_none_still_accumulates_stdout():
    result = run_streaming([sys.executable, "-c", "print('solo')"])

    assert result.returncode == 0
    assert "solo" in result.stdout


def test_cancel_terminates_process_without_raising():
    cancel = threading.Event()
    cancel.set()
    start = time.monotonic()

    result = run_streaming(
        [sys.executable, "-c", "import time;time.sleep(30)"],
        cancel=cancel,
    )

    assert time.monotonic() - start < 5
    assert isinstance(result, ProcessResult)


def test_timeout_terminates_and_raises():
    start = time.monotonic()

    with pytest.raises(ProcessTimeoutError):
        run_streaming(
            [sys.executable, "-c", "import time;time.sleep(30)"],
            timeout=0.3,
        )

    assert time.monotonic() - start < 5


def test_missing_binary_explains_that_joseante_installs_it():
    with pytest.raises(FileNotFoundError) as excinfo:
        run_streaming(["binario_que_no_existe_xyz"])

    message = str(excinfo.value)
    assert "binario_que_no_existe_xyz" in message
    assert "joseante lo instala solo al arrancar" in message
    assert "reinicia joseante" in message


def _alive(pid: int) -> bool:
    import subprocess

    out = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True
    ).stdout
    return str(pid) in out


@pytest.mark.skipif(sys.platform != "win32", reason="árbol de procesos de Windows")
def test_cancel_kills_grandchildren_too(tmp_path):
    # Como yt-dlp.exe: el proceso lanzado arranca un hijo que hace el trabajo.
    pid_file = tmp_path / "hijo.pid"
    child = "import time; time.sleep(60)"
    parent = (
        "import subprocess, sys, time;"
        f"p = subprocess.Popen([sys.executable, '-c', {child!r}]);"
        f"open({str(pid_file)!r}, 'w').write(str(p.pid));"
        "time.sleep(60)"
    )
    cancel = threading.Event()

    def cancel_when_child_runs():
        deadline = time.monotonic() + 20
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        cancel.set()

    threading.Thread(target=cancel_when_child_runs, daemon=True).start()
    started = time.monotonic()
    run_streaming([sys.executable, "-c", parent], cancel=cancel)

    # Sin matar el árbol, el nieto sigue vivo con la tubería abierta y
    # run_streaming no vuelve hasta que acaba (60 s): la descarga sigue sola.
    assert time.monotonic() - started < 15
    grandchild = int(pid_file.read_text())
    assert not _alive(grandchild)
