"""Barra de progreso en el botón de la barra de tareas de Windows.

Usa la interfaz COM ``ITaskbarList3`` (vía ``comtypes``) para pintar el avance
del trabajo actual sobre el icono de la app en la barra de tareas. Si COM no
está disponible o no hay ventana, todo se degrada a no-op sin romper la GUI.
"""

from __future__ import annotations

from typing import Callable

# Flags de ITaskbarList3 (TBPFLAG).
TBPF_NOPROGRESS = 0x0
TBPF_INDETERMINATE = 0x1
TBPF_NORMAL = 0x2
TBPF_ERROR = 0x4
TBPF_PAUSED = 0x8

# CLSID de la TaskbarList de Windows.
_CLSID_TASKBAR_LIST = "{56FDF344-FD6D-11d0-958A-006097C9A090}"

_STATE_FLAGS = {
    "idle": TBPF_NOPROGRESS,
    "running": TBPF_NORMAL,
    "done": TBPF_NORMAL,
    "warning": TBPF_PAUSED,
    "error": TBPF_ERROR,
    "cancelled": TBPF_PAUSED,
}

_ITaskbarList3: object | None = None


def progress_flag(state: str) -> int:
    """Devuelve el flag TBPFLAG del estado; ``NOPROGRESS`` si no se reconoce."""
    return _STATE_FLAGS.get(state, TBPF_NOPROGRESS)


def _taskbar_interface():
    """Clase comtypes de ``ITaskbarList3``, definida y cacheada en diferido."""
    global _ITaskbarList3
    if _ITaskbarList3 is not None:
        return _ITaskbarList3

    from ctypes import c_int, c_ulonglong
    from ctypes.wintypes import HWND

    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

    class ITaskbarList(IUnknown):
        _iid_ = GUID("{56FDF342-FD6D-11d0-958A-006097C9A090}")
        _methods_ = [
            COMMETHOD([], HRESULT, "HrInit"),
            COMMETHOD([], HRESULT, "AddTab", (["in"], HWND, "hwnd")),
            COMMETHOD([], HRESULT, "DeleteTab", (["in"], HWND, "hwnd")),
            COMMETHOD([], HRESULT, "ActivateTab", (["in"], HWND, "hwnd")),
            COMMETHOD([], HRESULT, "SetActiveAlt", (["in"], HWND, "hwnd")),
        ]

    class ITaskbarList2(ITaskbarList):
        _iid_ = GUID("{602D4995-B13A-429b-A66E-1935E44F4317}")
        _methods_ = [
            COMMETHOD(
                [], HRESULT, "MarkFullscreenWindow",
                (["in"], HWND, "hwnd"), (["in"], c_int, "fFullscreen"),
            ),
        ]

    class ITaskbarList3(ITaskbarList2):
        _iid_ = GUID("{ea1afb91-9e28-4b86-90e9-9e9f8a5eefaf}")
        _methods_ = [
            COMMETHOD(
                [], HRESULT, "SetProgressValue",
                (["in"], HWND, "hwnd"),
                (["in"], c_ulonglong, "ullCompleted"),
                (["in"], c_ulonglong, "ullTotal"),
            ),
            COMMETHOD(
                [], HRESULT, "SetProgressState",
                (["in"], HWND, "hwnd"), (["in"], c_int, "tbpFlags"),
            ),
        ]

    _ITaskbarList3 = ITaskbarList3
    return _ITaskbarList3


def _create_taskbar():
    """Crea el objeto COM ``ITaskbarList3`` ya inicializado."""
    import comtypes.client

    taskbar = comtypes.client.CreateObject(
        _CLSID_TASKBAR_LIST, interface=_taskbar_interface()
    )
    taskbar.HrInit()
    return taskbar


class TaskbarProgress:
    """Pinta el progreso del trabajo en el icono de la barra de tareas.

    ``hwnd_getter`` devuelve el HWND de la ventana (se resuelve en cada uso).
    ``creator`` existe para las pruebas; por defecto crea el objeto COM real.
    Cualquier fallo de COM o de ventana se ignora en silencio.
    """

    def __init__(
        self,
        hwnd_getter: Callable[[], int],
        creator: Callable[[], object] | None = None,
    ) -> None:
        self._hwnd_getter = hwnd_getter
        self._creator = creator or _create_taskbar
        self._taskbar: object | None = None
        self._failed = False

    def set_state(self, state: str) -> None:
        """Aplica el estado (color/forma) del TBPFLAG correspondiente."""
        self._call(lambda tb, hwnd: tb.SetProgressState(hwnd, progress_flag(state)))

    def set_paused(self) -> None:
        """Pinta la barra en pausa (amarilla) sin cambiar el estado del trabajo."""
        self._call(lambda tb, hwnd: tb.SetProgressState(hwnd, TBPF_PAUSED))

    def set_value(self, fraction: float) -> None:
        """Fija el avance en milésimas (0..1000) de la fracción ``0.0..1.0``."""
        completed = int(round(max(0.0, min(1.0, fraction)) * 1000))
        self._call(lambda tb, hwnd: tb.SetProgressValue(hwnd, completed, 1000))

    def clear(self) -> None:
        """Quita la barra del icono (sin progreso)."""
        self._call(lambda tb, hwnd: tb.SetProgressState(hwnd, TBPF_NOPROGRESS))

    def _ensure(self):
        """Crea el objeto COM la primera vez; ``None`` si no es posible."""
        if self._taskbar is not None or self._failed:
            return self._taskbar
        try:
            self._taskbar = self._creator()
        except Exception:
            self._failed = True
            self._taskbar = None
        return self._taskbar

    def _call(self, action) -> None:
        taskbar = self._ensure()
        if taskbar is None:
            return
        try:
            hwnd = self._hwnd_getter()
            if not hwnd:
                return
            action(taskbar, hwnd)
        except Exception:
            pass
