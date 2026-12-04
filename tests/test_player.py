"""Pruebas del módulo player (sin procesos reales)."""

import subprocess
import threading
import time

from joseante import player

TIMEOUT = 5.0


class FakeProcess:
    """Proceso falso: `finish=True` termina solo; si no, espera a terminate/kill."""

    def __init__(self, *, finish: bool) -> None:
        self.terminated = False
        self.killed = False
        self._done = threading.Event()
        if finish:
            self._done.set()

    def wait(self, timeout=None):
        self._done.wait()
        return 0

    def poll(self):
        return 0 if self._done.is_set() else None

    def terminate(self):
        self.terminated = True
        self._done.set()

    def kill(self):
        self.killed = True
        self._done.set()


class StubbornProcess:
    """Proceso que ignora `terminate()` y solo muere con `kill()`."""

    def __init__(self) -> None:
        self.terminated = False
        self.killed = False
        self._dead = threading.Event()

    def wait(self, timeout=None):
        if timeout is None:
            self._dead.wait()
            return 0
        if self._dead.is_set():
            return 0
        raise subprocess.TimeoutExpired("ffplay", timeout)

    def poll(self):
        return 0 if self._dead.is_set() else None

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True
        self._dead.set()


def wait_until(predicate, timeout=TIMEOUT):
    """Espera corta a que se cumpla `predicate`, con error si no llega."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("no se cumplió la condición esperada")


class StateLog:
    """Recoge los avisos de `on_state` y permite esperar a un estado."""

    def __init__(self) -> None:
        self._states: list[tuple[str, str, str]] = []
        self._cond = threading.Condition()

    def __call__(self, token: str, state: str, detail: str) -> None:
        with self._cond:
            self._states.append((token, state, detail))
            self._cond.notify_all()

    def wait_for(self, state: str, timeout: float = TIMEOUT):
        return self.wait_until(lambda states: any(s == state for _, s, _ in states), timeout)

    def wait_until(self, predicate, timeout: float = TIMEOUT):
        with self._cond:
            if not self._cond.wait_for(lambda: predicate(self._states), timeout=timeout):
                raise AssertionError(f"no llegó el estado esperado: {self._states}")
            return list(self._states)

    def states(self):
        with self._cond:
            return list(self._states)


def count_launches(monkeypatch):
    """Cuenta las llamadas reales a `_launch` (aunque la generación la descarte)."""
    launches: list[int] = []
    original = player.Player._launch

    def counting(self, *args, **kwargs):
        launches.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(player.Player, "_launch", counting)
    return launches


def test_play_direct_emits_states_and_passes_ffplay_flags(monkeypatch):
    run_calls = []
    popen_calls = []

    def fake_run(args, **kwargs):
        run_calls.append(args)
        raise AssertionError("no debe resolver con yt-dlp")

    def fake_popen(args, **kwargs):
        popen_calls.append((args, kwargs))
        return FakeProcess(finish=True)

    monkeypatch.setattr(player.subprocess, "run", fake_run)
    monkeypatch.setattr(player.subprocess, "Popen", fake_popen)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.play("a", "http://x/a.mp3", direct=True)
    log.wait_for(player.STATE_STOPPED)

    assert log.states() == [
        ("a", player.STATE_LOADING, ""),
        ("a", player.STATE_PLAYING, ""),
        ("a", player.STATE_STOPPED, ""),
    ]
    assert audio.current == ""
    assert run_calls == []
    args, kwargs = popen_calls[0]
    assert args == [
        "ffplay", "-nodisp", "-autoexit", "-loglevel", "error", "-i", "http://x/a.mp3"
    ]
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert kwargs["creationflags"] == player.proc.creation_flags()


def test_play_resolves_with_yt_dlp_and_uses_first_line(monkeypatch):
    run_calls = []
    popen_calls = []

    def fake_run(args, **kwargs):
        run_calls.append(args)
        return subprocess.CompletedProcess(
            args,
            0,
            stdout="\n  http://audio/1.mp3  \nhttp://audio/2.mp3\n",
            stderr="",
        )

    def fake_popen(args, **kwargs):
        popen_calls.append(args)
        return FakeProcess(finish=True)

    monkeypatch.setattr(player.subprocess, "run", fake_run)
    monkeypatch.setattr(player.subprocess, "Popen", fake_popen)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.play("a", "http://pagina/x", direct=False)
    log.wait_for(player.STATE_STOPPED)

    assert run_calls == [
        [
            "yt-dlp",
            "-g",
            "-f",
            "ba/b",
            "--no-playlist",
            "--no-warnings",
            "http://pagina/x",
        ]
    ]
    assert popen_calls[0][-1] == "http://audio/1.mp3"


def test_yt_dlp_failure_reports_error_and_does_not_launch(monkeypatch):
    popen_calls = []

    def fake_run(args, **kwargs):
        return subprocess.CompletedProcess(
            args, 1, stdout="", stderr="primer aviso\nerror final\n"
        )

    def fake_popen(args, **kwargs):
        popen_calls.append(args)
        return FakeProcess(finish=True)

    monkeypatch.setattr(player.subprocess, "run", fake_run)
    monkeypatch.setattr(player.subprocess, "Popen", fake_popen)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.play("a", "http://pagina/x", direct=False)
    log.wait_for(player.STATE_ERROR)

    assert log.states()[-1] == (
        "a",
        player.STATE_ERROR,
        "No se pudo abrir el audio: error final",
    )
    assert popen_calls == []


def test_yt_dlp_empty_output_reports_no_url(monkeypatch):
    def fake_run(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(player.subprocess, "run", fake_run)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.play("a", "http://pagina/x", direct=False)
    log.wait_for(player.STATE_ERROR)

    assert log.states()[-1] == (
        "a",
        player.STATE_ERROR,
        "No se pudo abrir el audio: yt-dlp no devolvió ninguna URL",
    )


def test_yt_dlp_timeout_reports_error(monkeypatch):
    def fake_run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, player.RESOLVE_TIMEOUT)

    monkeypatch.setattr(player.subprocess, "run", fake_run)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.play("a", "http://pagina/x", direct=False)
    log.wait_for(player.STATE_ERROR)

    assert log.states()[-1] == (
        "a",
        player.STATE_ERROR,
        "No se pudo abrir el audio: tardó demasiado.",
    )


def test_missing_yt_dlp_reports_error(monkeypatch):
    def fake_run(args, **kwargs):
        raise FileNotFoundError(args[0])

    monkeypatch.setattr(player.subprocess, "run", fake_run)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.play("a", "http://pagina/x", direct=False)
    log.wait_for(player.STATE_ERROR)

    assert log.states()[-1] == ("a", player.STATE_ERROR, "No se encontró yt-dlp.")


def test_yt_dlp_oserror_reports_cause(monkeypatch):
    def fake_run(args, **kwargs):
        raise OSError("fallo raro")

    monkeypatch.setattr(player.subprocess, "run", fake_run)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.play("a", "http://pagina/x", direct=False)
    log.wait_for(player.STATE_ERROR)

    token, state, detail = log.states()[-1]
    assert (token, state) == ("a", player.STATE_ERROR)
    assert "fallo raro" in detail


def test_play_another_token_stops_previous(monkeypatch):
    created = []

    def fake_popen(args, **kwargs):
        process = FakeProcess(finish=(args[-1] != "http://a"))
        created.append(process)
        return process

    monkeypatch.setattr(player.subprocess, "Popen", fake_popen)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.play("a", "http://a", direct=True)
    log.wait_for(player.STATE_PLAYING)
    audio.play("b", "http://b", direct=True)

    log.wait_until(lambda states: ("b", player.STATE_STOPPED, "") in states)

    assert created[0].terminated is True
    assert ("a", player.STATE_STOPPED, "") in log.states()
    assert audio.current == ""


def test_stop_right_after_popen_keeps_order(monkeypatch):
    created = []
    popen_done = threading.Event()

    def fake_popen(args, **kwargs):
        process = FakeProcess(finish=False)
        created.append(process)
        popen_done.set()
        return process

    monkeypatch.setattr(player.subprocess, "Popen", fake_popen)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.play("a", "http://a", direct=True)
    assert popen_done.wait(TIMEOUT)
    audio.stop()
    log.wait_until(lambda states: ("a", player.STATE_STOPPED, "") in states)

    assert [state for _, state, _ in log.states()] == ["loading", "playing", "stopped"]
    assert created[0].terminated is True


def test_stop_during_resolution_does_not_launch(monkeypatch):
    entered = threading.Event()
    gate = threading.Event()
    popen_calls = []

    def fake_run(args, **kwargs):
        entered.set()
        gate.wait(TIMEOUT)
        return subprocess.CompletedProcess(args, 0, stdout="http://audio\n", stderr="")

    def fake_popen(args, **kwargs):
        popen_calls.append(args)
        return FakeProcess(finish=True)

    launches = count_launches(monkeypatch)
    monkeypatch.setattr(player.subprocess, "run", fake_run)
    monkeypatch.setattr(player.subprocess, "Popen", fake_popen)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.play("a", "http://pagina", direct=False)
    assert entered.wait(TIMEOUT)
    audio.stop()
    gate.set()

    wait_until(lambda: len(launches) == 1)
    assert popen_calls == []


def test_generation_discards_old_resolution(monkeypatch):
    entered = threading.Event()
    gate = threading.Event()
    run_calls = []
    popen_calls = []

    def fake_run(args, **kwargs):
        run_calls.append(args)
        if len(run_calls) == 1:
            entered.set()
            gate.wait(TIMEOUT)
        return subprocess.CompletedProcess(args, 0, stdout="http://audio\n", stderr="")

    def fake_popen(args, **kwargs):
        popen_calls.append(args)
        return FakeProcess(finish=True)

    launches = count_launches(monkeypatch)
    monkeypatch.setattr(player.subprocess, "run", fake_run)
    monkeypatch.setattr(player.subprocess, "Popen", fake_popen)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.play("a", "http://pagina", direct=False)
    assert entered.wait(TIMEOUT)
    audio.stop()
    audio.play("a", "http://pagina", direct=False)
    log.wait_for(player.STATE_PLAYING)

    gate.set()
    wait_until(lambda: len(launches) == 2)
    wait_until(lambda: len(run_calls) == 2)

    assert len(popen_calls) == 1


def test_stop_kills_process_that_ignores_terminate(monkeypatch):
    created = []

    def fake_popen(args, **kwargs):
        process = StubbornProcess()
        created.append(process)
        return process

    monkeypatch.setattr(player.subprocess, "Popen", fake_popen)
    log = StateLog()
    audio = player.Player(on_state=log)

    assert player.STOP_TIMEOUT == 2.0
    audio.play("a", "http://a", direct=True)
    log.wait_for(player.STATE_PLAYING)
    audio.stop()

    assert created[0].terminated is True
    assert created[0].killed is True
    assert ("a", player.STATE_STOPPED, "") in log.states()


def test_stop_without_anything_does_nothing(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("no debe llamarse")

    monkeypatch.setattr(player.subprocess, "run", boom)
    monkeypatch.setattr(player.subprocess, "Popen", boom)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.stop()

    assert audio.current == ""
    assert log.states() == []


def test_missing_ffplay_reports_error(monkeypatch):
    def fake_popen(args, **kwargs):
        raise FileNotFoundError(args[0])

    monkeypatch.setattr(player.subprocess, "Popen", fake_popen)
    log = StateLog()
    audio = player.Player(on_state=log)

    audio.play("a", "http://a", direct=True)
    log.wait_for(player.STATE_ERROR)

    assert log.states()[-1] == (
        "a",
        player.STATE_ERROR,
        "No se encontró ffplay (viene con ffmpeg).",
    )


def test_available_uses_shutil_which(monkeypatch):
    monkeypatch.setattr(player.shutil, "which", lambda name: "C:/ff/ffplay.exe")
    assert player.Player(ffplay="ffplay").available() is True

    monkeypatch.setattr(player.shutil, "which", lambda name: None)
    assert player.Player(ffplay="ffplay").available() is False


PROBE_SECONDS = 0.5


class LockProbe:
    """`on_state` que comprueba desde otro hilo si el cerrojo del Player está libre."""

    def __init__(self) -> None:
        self.audio = None
        self.held_during: list[str] = []
        self.log = StateLog()

    def __call__(self, token: str, state: str, detail: str) -> None:
        reader = threading.Thread(target=lambda: self.audio.current, daemon=True)
        reader.start()
        reader.join(PROBE_SECONDS)
        if reader.is_alive():
            self.held_during.append(state)
        self.log(token, state, detail)


def probed_player() -> LockProbe:
    probe = LockProbe()
    probe.audio = player.Player(on_state=probe)
    return probe


def test_playing_and_natural_end_are_emitted_without_the_lock(monkeypatch):
    monkeypatch.setattr(
        player.subprocess, "Popen", lambda *a, **k: FakeProcess(finish=True)
    )
    probe = probed_player()
    probe.audio.play("a", "http://a", direct=True)
    probe.log.wait_for(player.STATE_STOPPED, timeout=TIMEOUT)
    assert probe.held_during == []


def test_ffplay_error_is_emitted_without_the_lock(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("ffplay")

    monkeypatch.setattr(player.subprocess, "Popen", missing)
    probe = probed_player()
    probe.audio.play("a", "http://a", direct=True)
    probe.log.wait_for(player.STATE_ERROR, timeout=TIMEOUT)
    assert probe.held_during == []


def test_caller_holding_its_lock_does_not_deadlock_with_on_state(monkeypatch):
    """El caso del controller: su cerrojo cogido al llamar, y también en `on_state`."""

    def slow_popen(*args, **kwargs):
        time.sleep(0.05)
        return FakeProcess(finish=False)

    monkeypatch.setattr(player.subprocess, "Popen", slow_popen)
    outer = threading.RLock()
    log = StateLog()

    def on_state(token, state, detail):
        with outer:
            log(token, state, detail)

    audio = player.Player(on_state=on_state)
    done = threading.Event()

    def caller():
        with outer:
            audio.play("a", "http://a", direct=True)
            time.sleep(0.3)
            _ = audio.current
        done.set()

    threading.Thread(target=caller, daemon=True).start()
    assert done.wait(3.0), "inversión de cerrojos entre el llamante y el Player"
    log.wait_for(player.STATE_PLAYING)
    audio.stop()


def test_states_keep_their_order_with_a_slow_on_state(monkeypatch):
    monkeypatch.setattr(
        player.subprocess, "Popen", lambda *a, **k: FakeProcess(finish=False)
    )
    entered = threading.Event()
    gate = threading.Event()
    log = StateLog()

    def on_state(token, state, detail):
        if state == player.STATE_PLAYING:
            entered.set()
            assert gate.wait(TIMEOUT)
        log(token, state, detail)

    audio = player.Player(on_state=on_state)
    audio.play("a", "http://a", direct=True)
    assert entered.wait(TIMEOUT)
    audio.stop()  # no espera al hilo que está entregando: se lo deja encolado
    assert ("a", player.STATE_STOPPED, "") not in log.states()
    gate.set()
    log.wait_for(player.STATE_STOPPED)

    assert [state for _, state, _ in log.states()] == ["loading", "playing", "stopped"]


def test_failing_on_state_does_not_lose_the_next_states(monkeypatch, caplog):
    monkeypatch.setattr(
        player.subprocess, "Popen", lambda *a, **k: FakeProcess(finish=True)
    )
    log = StateLog()

    def on_state(token, state, detail):
        if state == player.STATE_LOADING:
            raise RuntimeError("roto")
        log(token, state, detail)

    audio = player.Player(on_state=on_state)
    audio.play("a", "http://a", direct=True)
    log.wait_for(player.STATE_STOPPED)

    assert "Falló el aviso de estado" in caplog.text
