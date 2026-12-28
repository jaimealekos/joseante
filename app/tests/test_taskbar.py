"""Pruebas del módulo taskbar (progreso en la barra de tareas de Windows)."""

import ctypes
from ctypes import wintypes

import pytest

from joseante import taskbar
from joseante.taskbar import (
    TBPF_ERROR,
    TBPF_NOPROGRESS,
    TBPF_NORMAL,
    TBPF_PAUSED,
    TaskbarProgress,
    progress_flag,
)


class FakeTaskbar:
    """Doble del objeto COM que registra las llamadas."""

    def __init__(self):
        self.calls = []

    def HrInit(self):
        self.calls.append(("HrInit",))

    def SetProgressState(self, hwnd, flags):
        self.calls.append(("state", hwnd, flags))

    def SetProgressValue(self, hwnd, completed, total):
        self.calls.append(("value", hwnd, completed, total))


def test_progress_flag_maps_known_states():
    assert progress_flag("idle") == TBPF_NOPROGRESS
    assert progress_flag("running") == TBPF_NORMAL
    assert progress_flag("done") == TBPF_NORMAL
    assert progress_flag("error") == TBPF_ERROR
    assert progress_flag("cancelled") == TBPF_PAUSED
    assert progress_flag("warning") == TBPF_PAUSED


def test_progress_flag_unknown_state_is_no_progress():
    assert progress_flag("vaya") == TBPF_NOPROGRESS


def test_set_state_uses_flag_of_state():
    fake = FakeTaskbar()
    progress = TaskbarProgress(lambda: 42, creator=lambda: fake)

    progress.set_state("error")

    assert fake.calls == [("state", 42, TBPF_ERROR)]


def test_set_value_scales_fraction_to_thousandths():
    fake = FakeTaskbar()
    progress = TaskbarProgress(lambda: 7, creator=lambda: fake)

    progress.set_value(0.42)

    assert fake.calls == [("value", 7, 420, 1000)]


def test_set_value_clamps_out_of_range():
    fake = FakeTaskbar()
    progress = TaskbarProgress(lambda: 7, creator=lambda: fake)

    progress.set_value(2.0)
    progress.set_value(-1.0)

    assert fake.calls == [("value", 7, 1000, 1000), ("value", 7, 0, 1000)]


def test_set_paused_paints_paused_flag():
    fake = FakeTaskbar()
    progress = TaskbarProgress(lambda: 7, creator=lambda: fake)

    progress.set_paused()

    assert fake.calls == [("state", 7, TBPF_PAUSED)]


def test_set_paused_degrades_to_no_op_without_window():
    fake = FakeTaskbar()
    progress = TaskbarProgress(lambda: 0, creator=lambda: fake)

    progress.set_paused()

    assert fake.calls == []


def test_clear_removes_progress():
    fake = FakeTaskbar()
    progress = TaskbarProgress(lambda: 3, creator=lambda: fake)

    progress.clear()

    assert fake.calls == [("state", 3, TBPF_NOPROGRESS)]


def test_taskbar_object_is_created_only_once():
    fake = FakeTaskbar()
    created = []

    def creator():
        created.append(1)
        return fake

    progress = TaskbarProgress(lambda: 1, creator=creator)
    progress.set_value(0.1)
    progress.set_state("running")

    assert created == [1]


def test_creator_failure_degrades_to_no_op():
    def boom():
        raise OSError("no hay COM")

    progress = TaskbarProgress(lambda: 1, creator=boom)

    progress.set_state("running")
    progress.set_value(0.5)
    progress.clear()


def test_missing_window_skips_calls():
    fake = FakeTaskbar()
    progress = TaskbarProgress(lambda: 0, creator=lambda: fake)

    progress.set_value(0.5)
    progress.set_state("running")

    assert fake.calls == []


@pytest.fixture
def com_apartment():
    """COM en el hilo de la prueba: ``comtypes`` solo lo prepara en el que lo importó.

    No se deshace: el recolector puede liberar el objeto COM después de la prueba, y
    hacerlo con COM ya cerrado es una violación de acceso.
    """
    pytest.importorskip("comtypes").CoInitialize()


@pytest.fixture
def hidden_hwnd():
    """HWND de una ventana nativa creada sin ``WS_VISIBLE``: nunca se muestra."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    hwnd = user32.CreateWindowExW(
        0, "STATIC", "joseante-prueba", 0, 0, 0, 0, 0, None, None, None, None
    )
    assert hwnd, f"no se pudo crear la ventana: error {ctypes.get_last_error()}"
    yield hwnd
    user32.DestroyWindow(hwnd)


def test_real_com_object_accepts_a_real_window(com_apartment, hidden_hwnd):
    """Con COM de verdad un HRESULT de fallo lanza: aquí no hay nada que lo tape."""
    com = taskbar._create_taskbar()

    com.SetProgressState(hidden_hwnd, TBPF_NORMAL)
    com.SetProgressValue(hidden_hwnd, 420, 1000)
    com.SetProgressState(hidden_hwnd, TBPF_PAUSED)
    com.SetProgressState(hidden_hwnd, TBPF_NOPROGRESS)


def test_progress_uses_the_real_com_object_with_a_real_window(com_apartment, hidden_hwnd):
    calls = []
    real = taskbar._create_taskbar()

    class Spy:
        def SetProgressValue(self, hwnd, completed, total):
            real.SetProgressValue(hwnd, completed, total)
            calls.append((hwnd, completed, total))

        def SetProgressState(self, hwnd, flag):
            real.SetProgressState(hwnd, flag)
            calls.append((hwnd, flag))

    progress = TaskbarProgress(lambda: hidden_hwnd, creator=Spy)

    progress.set_value(0.42)
    progress.clear()

    assert calls == [(hidden_hwnd, 420, 1000), (hidden_hwnd, TBPF_NOPROGRESS)]
