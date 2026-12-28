"""Prueba del exe real con WebView2 real, sin mostrar ninguna ventana.

Solo corre con `JOSEANTE_EXE=<ruta del exe>` (lo hace `deploy.ps1` tras compilar):
`webui.HIDDEN_WINDOW_ENV` oculta la ventana y la vista se lee por CDP con
`WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`, que el propio WebView2 atiende. El exe se
copia a una carpeta temporal para que su `config.ini` no sea el de `dist/` y la
marca de actualización evite el `yt-dlp -U` de arranque. `instance.PORT_ENV` le da
otro puerto: puede correr con un joseante abierto, que ni se entera. No hace falta red.
"""

import ctypes
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.request
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from joseante import config, instance, webui

EXE_ENV = "JOSEANTE_EXE"
EXE = os.environ.get(EXE_ENV, "")
pytestmark = pytest.mark.skipif(not EXE, reason=f"solo con {EXE_ENV}=<ruta del exe>")

WEBVIEW2_ARGS_ENV = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
START_SECONDS = 90.0     # descomprimir el exe y arrancar WebView2 en frío
EXIT_SECONDS = 30.0
POLL_SECONDS = 0.05
HTTP_SECONDS = 2.0
CREATE_NO_WINDOW = 0x08000000
WM_CLOSE = 0x0010
WM_GETICON = 0x007F
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
TH32CS_SNAPPROCESS = 0x2
INVALID_HANDLE = wintypes.HANDLE(-1).value
PROBE_MARK = "joseante-prueba"
REPO = Path(__file__).resolve().parent.parent

# Lo que se pregunta a la vista cuando ya está arrancada.
VIEW_PROBE = """(async () => {
  await document.fonts.ready;
  const iosevka = [...document.fonts].filter((face) => face.family.includes("Iosevka"));
  const font = '16px "Iosevka"';
  await document.fonts.load(font);
  return JSON.stringify({
    folder: document.querySelector("#folder").value,
    job: document.body.dataset.job,
    fontFamily: getComputedStyle(document.body).fontFamily,
    fontUsable: document.fonts.check(font),
    fontStatus: iosevka.map((face) => face.status),
    logoWidth: document.querySelector(".logo svg").getBoundingClientRect().width,
    apply: typeof window.joseante?.apply,
    hidden: document.visibilityState,
  });
})()"""


class ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * wintypes.MAX_PATH),
    ]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
ENUM_WINDOWS_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [ENUM_WINDOWS_PROC, wintypes.LPARAM]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.LoadImageW.argtypes = [
    wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT,
]
user32.LoadImageW.restype = wintypes.HANDLE
user32.DestroyIcon.argtypes = [wintypes.HICON]


class IconInfo(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class Bitmap(ctypes.Structure):
    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", wintypes.LPVOID),
    ]


user32.GetIconInfo.argtypes = [wintypes.HICON, ctypes.POINTER(IconInfo)]
gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID]
gdi32.GetBitmapBits.argtypes = [wintypes.HBITMAP, wintypes.LONG, wintypes.LPVOID]
gdi32.DeleteObject.argtypes = [wintypes.HANDLE]


def process_table() -> dict[int, tuple[int, str]]:
    """Procesos del sistema: pid -> (pid del padre, nombre del ejecutable)."""
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    assert snapshot != INVALID_HANDLE, f"Toolhelp falló: {ctypes.get_last_error()}"
    table = {}
    entry = ProcessEntry()
    entry.dwSize = ctypes.sizeof(ProcessEntry)
    try:
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            table[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return table


def grow_tree(tree: dict[int, str]) -> None:
    """Añade a `tree` (pid -> nombre) los descendientes vivos que aún no tenga."""
    table = process_table()
    added = True
    while added:
        added = False
        for pid, (parent, name) in table.items():
            if parent in tree and pid not in tree:
                tree[pid] = name
                added = True


def alive_in_tree(tree: dict[int, str]) -> list[tuple[int, str]]:
    """Los de `tree` que siguen vivos; el nombre descarta un pid ya reutilizado."""
    table = process_table()
    return [(pid, name) for pid, name in tree.items() if pid in table and table[pid][1] == name]


def windows_of(pids: set[int]) -> list[int]:
    """Ventanas de nivel superior, visibles o no, de esos procesos."""
    found = []

    @ENUM_WINDOWS_PROC
    def visit(hwnd, _param):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value in pids:
            found.append(hwnd)
        return True

    user32.EnumWindows(visit, 0)
    return found


def window_title(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value


def icon_bits(icon: int) -> tuple[int, int, bytes]:
    """Ancho, alto y píxeles de color de un HICON."""
    info = IconInfo()
    assert user32.GetIconInfo(icon, ctypes.byref(info)), "el HICON no es válido"
    try:
        bitmap = Bitmap()
        gdi32.GetObjectW(info.hbmColor, ctypes.sizeof(Bitmap), ctypes.byref(bitmap))
        size = bitmap.bmWidthBytes * bitmap.bmHeight
        pixels = ctypes.create_string_buffer(size)
        gdi32.GetBitmapBits(info.hbmColor, size, pixels)
        return bitmap.bmWidth, bitmap.bmHeight, pixels.raw
    finally:
        gdi32.DeleteObject(info.hbmColor)
        gdi32.DeleteObject(info.hbmMask)


def file_icon_bits(path: Path, width: int, height: int) -> tuple[int, int, bytes]:
    icon = user32.LoadImageW(None, str(path), IMAGE_ICON, width, height, LR_LOADFROMFILE)
    assert icon, f"no se pudo cargar {path}: error {ctypes.get_last_error()}"
    try:
        return icon_bits(icon)
    finally:
        user32.DestroyIcon(icon)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def page_websocket(port: int) -> str | None:
    """URL de depuración de la página de la vista; `None` si aún no está."""
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/json", timeout=HTTP_SECONDS
        ) as answer:
            targets = json.load(answer)
    except OSError:
        return None
    for target in targets:
        if target.get("type") == "page" and target.get("url", "").endswith("index.html"):
            return target["webSocketDebuggerUrl"]
    return None


def evaluate(websocket_url: str, expression: str) -> object:
    """Ejecuta `expression` en la página, con `await`, y devuelve su valor."""
    import websocket

    connection = websocket.create_connection(websocket_url, timeout=START_SECONDS)
    try:
        connection.send(
            json.dumps(
                {
                    "id": 1,
                    "method": "Runtime.evaluate",
                    "params": {
                        "expression": expression,
                        "awaitPromise": True,
                        "returnByValue": True,
                    },
                }
            )
        )
        while True:
            reply = json.loads(connection.recv())
            if reply.get("id") == 1:
                break
    finally:
        connection.close()
    assert "exceptionDetails" not in reply["result"], reply["result"]
    return reply["result"]["result"].get("value")


def prepare_folder(folder: Path) -> Path:
    """Copia el exe con un `config.ini` que no pide actualizar yt-dlp."""
    exe = folder / "joseante.exe"
    shutil.copy2(EXE, exe)
    settings = config.Config(
        output_dir=folder / PROBE_MARK,
        last_update=datetime.now(timezone.utc).isoformat(),
    )
    config.save_config(settings, folder / "config.ini")
    return exe


def watch_until_view_answers(process, tree, port, record):
    """Vigila ventanas y foco hasta que la vista ha terminado de arrancar."""
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline:
        assert process.poll() is None, f"el exe terminó solo, código {process.returncode}"
        record()
        websocket_url = page_websocket(port)
        if websocket_url is not None:
            ready = evaluate(
                websocket_url,
                "document.body.dataset.job !== undefined && "
                'document.querySelector("#folder").value !== ""',
            )
            if ready:
                return websocket_url
        time.sleep(POLL_SECONDS)
    raise AssertionError(
        f"la vista no llamó a ready en {START_SECONDS} s; procesos: {sorted(tree.values())}"
    )


def main_window(tree: dict[int, str]) -> int:
    for hwnd in windows_of(set(tree)):
        if window_title(hwnd) == webui.WINDOW_TITLE:
            return hwnd
    raise AssertionError("no aparece la ventana principal entre las del árbol de procesos")


def stop_leftovers(tree: dict[int, str]) -> None:
    """Si algo falló a medias, no deja el exe ni WebView2 detrás."""
    for pid, _name in alive_in_tree(tree):
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
        )


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    """Arranca el exe, lo observa, lo cierra como el usuario y devuelve lo visto."""
    folder = tmp_path_factory.mktemp("exe")
    exe = prepare_folder(folder)
    port = free_port()
    env = {
        **os.environ,
        webui.HIDDEN_WINDOW_ENV: "1",
        instance.PORT_ENV: str(free_port()),
        WEBVIEW2_ARGS_ENV: f"--remote-debugging-port={port}",
    }
    result = SimpleNamespace(folder=folder, visible=[], foreground=[])
    process = subprocess.Popen([str(exe)], env=env, creationflags=CREATE_NO_WINDOW)
    tree = {process.pid: exe.name}

    def record():
        grow_tree(tree)
        pids = set(tree)
        for hwnd in windows_of(pids):
            if user32.IsWindowVisible(hwnd):
                result.visible.append((hwnd, window_title(hwnd)))
        front = user32.GetForegroundWindow()
        if front in windows_of(pids):
            result.foreground.append((front, window_title(front)))

    try:
        websocket_url = watch_until_view_answers(process, tree, port, record)
        result.view = json.loads(evaluate(websocket_url, VIEW_PROBE))
        record()
        result.hwnd = main_window(tree)
        big_icon = user32.SendMessageW(result.hwnd, WM_GETICON, ICON_BIG, 0)
        assert big_icon, "la ventana no tiene icono"
        result.icon = icon_bits(big_icon)
        result.processes = dict(tree)

        user32.PostMessageW(result.hwnd, WM_CLOSE, 0, 0)
        result.exit_code = process.wait(EXIT_SECONDS)
        deadline = time.monotonic() + EXIT_SECONDS
        while alive_in_tree(tree) and time.monotonic() < deadline:
            time.sleep(POLL_SECONDS)
        result.left = alive_in_tree(tree)
    finally:
        stop_leftovers(tree)
    return result


def test_the_view_called_ready_and_got_the_real_options(run):
    assert run.view["apply"] == "function"
    assert run.view["job"] is not None
    assert Path(run.view["folder"]) == run.folder / PROBE_MARK


def test_iosevka_is_really_loaded(run):
    assert run.view["fontFamily"].startswith(("Iosevka", '"Iosevka"'))
    assert run.view["fontUsable"] is True
    assert "loaded" in run.view["fontStatus"]


def test_the_logo_of_the_view_loads(run):
    assert run.view["logoWidth"] > 0


def test_the_window_has_the_icon_of_the_project(run):
    width, height, _pixels = run.icon
    assert run.icon == file_icon_bits(REPO / "assets" / "icono.ico", width, height)


def test_no_window_was_shown_and_the_focus_was_not_taken(run):
    assert run.visible == []
    assert run.foreground == []


def test_the_exe_uses_webview2(run):
    names = {name.lower() for name in run.processes.values()}
    assert "msedgewebview2.exe" in names


def test_closing_ends_with_code_zero_and_no_process_left(run):
    assert run.exit_code == 0
    assert run.left == []


def test_the_bundle_has_only_the_files_of_the_view():
    readers = pytest.importorskip("PyInstaller.archive.readers")
    names = {name.replace("\\", "/") for name in readers.CArchiveReader(EXE).toc}
    bundled = {name for name in names if name.startswith("assets/")}

    assert bundled == {
        "assets/icono.ico",
        "assets/ui/index.html",
        "assets/ui/app.js",
        "assets/ui/app.css",
        "assets/ui/letrero.js",
        "assets/ui/ladron-personaje.js",
        "assets/ui/ladron-atrezo.js",
        "assets/ui/ladron-director.js",
        "assets/ui/ladron-escena.js",
        "assets/ui/ladron-decorado.js",
        "assets/ui/ladron-ambiente.js",
        "assets/ui/fonts/iosevka-latin-400-normal.woff2",
        "assets/ui/fonts/iosevka-latin-600-normal.woff2",
        "assets/ui/fonts/OFL-iosevka.txt",
        "assets/ui/fonts/LICENCIAS.md",
    }
