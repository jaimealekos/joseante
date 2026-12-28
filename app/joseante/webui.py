"""Ventana de pywebview: expone `Api`, entrega eventos a la vista y da lo nativo.

Sin lógica de negocio: todo lo decide `controller`. Aquí solo vive lo que necesita
la ventana: el hilo único que llama a `evaluate_js`, la barra de tareas, los
selectores nativos de carpeta e imagen, y el portapapeles.
"""

import ctypes
import itertools
import json
import logging
import os
import queue
import sys
import threading
import time
import winreg
from ctypes import wintypes
from pathlib import Path
from typing import Callable

import webview

from . import player as player_module
from . import taskbar as taskbar_module
from . import tools
from .config import Config, data_dir
from .cookies import CookieRecord

log = logging.getLogger(__name__)

UI_FLUSH_MS = 100
DELIVERY_ATTEMPTS = 30  # entregas seguidas fallidas antes de descartar; unos 3 s
WINDOW_TITLE = "joseante"
WINDOW_WIDTH = 1616     # cliente de 1600x1180: ancho máximo de .app y franja panorámica del ladrón (≥1360)
WINDOW_HEIGHT = 1219
WINDOW_MIN_SIZE = (1056, 883)  # cliente 1040x844: franja de 144 px y 3 + 3 líneas de tabla y bitácora
SM_CXFULLSCREEN = 16
SM_CYFULLSCREEN = 17
WINDOW_BACKGROUND = "#0B110D"  # --ink-1: sin parpadeo blanco al abrir
WEB_ENGINE = "edgechromium"
UI_INDEX = "index.html"
CLOSE_EVENT = "close"
# Solo para pruebas del exe real: con valor, la ventana no se muestra ni toma el foco.
HIDDEN_WINDOW_ENV = "JOSEANTE_HIDDEN_WINDOW"
OFFSCREEN_POSITION = -32000
IMAGE_FILE_TYPES = ("Imágenes (*.jpg;*.jpeg;*.png;*.webp)",)
BROWSER_DIR_NAME = "navegador"
LOGIN_WINDOW_SIZE = (980, 760)
COOKIES_WAIT_SECONDS = 10.0
NOTIFY_SECONDS = 10
NOTIFY_WAIT_SECONDS = 5.0  # lo que espera a que el hilo de la interfaz prepare el aviso
NOTIFY_TEXT_MAX = 63   # límite del texto de un NotifyIcon
SW_RESTORE = 9

URL_POLL_SECONDS = 0.2
THREAD_STOP_SECONDS = 2.0
CLIPBOARD_ATTEMPTS = 5
CLIPBOARD_RETRY_SECONDS = 0.05
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
MB_ICONERROR = 0x10

# Claves de EdgeUpdate del runtime y de los canales que traen WebView2.
_WEBVIEW2_CLIENTS = (
    "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
    "{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}",
    "{0D50BFEC-CD6A-4F9A-964C-C7416E3ACB10}",
    "{65C35B14-6C1D-4122-AC46-7148CC9D6497}",
)
_WEBVIEW2_KEYS = (
    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients"),
    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients"),
    (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\EdgeUpdate\Clients"),
)
WEBVIEW2_MISSING = (
    "joseante necesita Microsoft Edge WebView2 Runtime y no está instalado.\n\n"
    "Bájalo de https://developer.microsoft.com/microsoft-edge/webview2/ "
    "(instalador «Evergreen») y vuelve a abrir joseante."
)


class EventPump:
    """Agrupa lo pendiente y lo entrega desde un único hilo, como mucho cada intervalo.

    De varios `track` de una misma pista o varios `progress` queda solo el último,
    colocado donde llegó ese último: nunca adelanta a lo que le precedía.

    Un lote que falla se reintenta junto con lo nuevo. Tras `DELIVERY_ATTEMPTS` fallos
    seguidos se descarta, y la siguiente entrega correcta llama a `on_recovered`.
    """

    def __init__(
        self,
        deliver: Callable[[list[dict]], None],
        interval: float = UI_FLUSH_MS / 1000,
        on_recovered: Callable[[], object] = lambda: None,
    ) -> None:
        self._deliver = deliver
        self._interval = interval
        self._on_recovered = on_recovered
        self._failures = 0
        self._lost = False
        self._lock = threading.Lock()
        self._pending: dict[object, dict] = {}
        self._serial = itertools.count()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def emit(self, event: dict) -> None:
        """Encola `event`; se puede llamar desde cualquier hilo y no bloquea."""
        key = self._key(event)
        with self._lock:
            self._pending.pop(key, None)
            self._pending[key] = event

    def start(self) -> None:
        """Arranca el hilo de entrega; repetirlo (recarga de la vista) no hace nada."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """Para el hilo de entrega; lo que quede sin entregar se descarta."""
        self._stop.set()
        # Cerrar la ventana desde una entrega llega aquí en el propio hilo de entrega.
        if self._thread not in (None, threading.current_thread()):
            self._thread.join(THREAD_STOP_SECONDS)
            if self._thread.is_alive():
                log.warning(
                    "El hilo de entrega no paró en %s s; se sigue sin esperarlo.",
                    THREAD_STOP_SECONDS,
                )

    def _key(self, event: dict) -> object:
        kind = event.get("type")
        if kind == "track":
            return ("track", event.get("index"))
        if kind == "progress":
            return "progress"
        return next(self._serial)

    def _take(self) -> dict[object, dict]:
        with self._lock:
            batch = self._pending
            self._pending = {}
        return batch

    def _restore(self, batch: dict[object, dict]) -> None:
        """Devuelve un lote delante de lo nuevo; lo repetido se queda con lo último."""
        with self._lock:
            for key in self._pending:
                batch.pop(key, None)
            batch.update(self._pending)
            self._pending = batch

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            batch = self._take()
            if batch:
                self._deliver_batch(batch)

    def _deliver_batch(self, batch: dict[object, dict]) -> None:
        try:
            self._deliver(list(batch.values()))
        except Exception:
            log.exception("No se pudieron entregar %d eventos a la vista", len(batch))
            self._after_failure(batch)
            return
        self._failures = 0
        if self._lost:
            self._lost = False
            self._on_recovered()

    def _after_failure(self, batch: dict[object, dict]) -> None:
        self._failures += 1
        if self._failures < DELIVERY_ATTEMPTS:
            self._restore(batch)
            return
        log.error(
            "Se descartan %d eventos tras %d entregas fallidas seguidas.",
            len(batch),
            self._failures,
        )
        self._failures = 0
        self._lost = True


class Api:
    """Métodos que la vista llama. Devuelven JSON y nunca lanzan: un fallo es `{"error": texto}`."""

    def __init__(self, controller: object, on_ready: Callable[[], None]) -> None:
        self._controller = controller
        self._on_ready = on_ready

    def _call(self, method: str, *args: object) -> object:
        try:
            result = getattr(self._controller, method)(*args)
        except Exception as exc:
            log.exception("Falló %s", method)
            return {"error": str(exc) or type(exc).__name__}
        return {} if result is None else result

    def ready(self):
        snapshot = self._call("ready")
        self._on_ready()
        return snapshot

    def set_option(self, key, value):
        return self._call("set_option", key, value)

    def set_sources(self, order, off):
        return self._call("set_sources", order, off)

    def set_url(self, text):
        return self._call("set_url", text)

    def inspect(self, url):
        return self._call("inspect", url)

    def paste(self):
        return self._call("paste")

    def submit(self, text, scope=""):
        return self._call("submit", text, scope)

    def remove_queued(self, index):
        return self._call("remove_queued", index)

    def cancel(self):
        return self._call("cancel")

    def browse_folder(self):
        return self._call("browse_folder")

    def open_folder(self):
        return self._call("open_folder")

    def open_source(self, index):
        return self._call("open_source", index)

    def open_track_file(self, index):
        return self._call("open_track_file", index)

    def open_track_folder(self, index):
        return self._call("open_track_folder", index)

    def open_result_file(self, index):
        return self._call("open_result_file", index)

    def history(self):
        return self._call("history")

    def open_history(self, index):
        return self._call("open_history", index)

    def retry_failed(self):
        return self._call("retry_failed")

    def update_tools(self):
        return self._call("update_tools")

    def retry_track(self, index, mode, link=""):
        return self._call("retry_track", index, mode, link)

    def copy_log(self):
        return self._call("copy_log")

    def test_soulseek(self):
        return self._call("test_soulseek")

    def login(self, site_key):
        return self._call("login", site_key)

    def logout(self, site_key):
        return self._call("logout", site_key)

    def activate_bookmark(self):
        return self._call("activate_bookmark")

    def open_repository(self):
        return self._call("open_repository")

    def show_welcome(self):
        return self._call("show_welcome")

    def answer(self, dialog_id, value):
        return self._call("answer", dialog_id, value)

    def choose_image(self, dialog_id):
        return self._call("choose_image", dialog_id)

    def play(self, kind, track_index, candidate_index):
        return self._call("play", kind, track_index, candidate_index)

    def stop_player(self):
        return self._call("stop_player")


def _clipboard_api() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    """`user32` y `kernel32` con los tipos de 64 bits que usa el portapapeles."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    return user32, kernel32


def _open_clipboard(user32: ctypes.WinDLL) -> None:
    """Abre el portapapeles, reintentando porque otro programa puede tenerlo un instante."""
    for attempt in range(CLIPBOARD_ATTEMPTS):
        if user32.OpenClipboard(None):
            return
        if attempt + 1 < CLIPBOARD_ATTEMPTS:
            time.sleep(CLIPBOARD_RETRY_SECONDS)
    raise OSError("El portapapeles está ocupado por otro programa; prueba otra vez.")


def _read_clipboard() -> str:
    """Texto del portapapeles; `""` si no contiene texto."""
    user32, kernel32 = _clipboard_api()
    _open_clipboard(user32)
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise OSError("No se pudo leer el portapapeles.")
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _write_clipboard(text: str) -> None:
    """Sustituye el contenido del portapapeles por `text`."""
    user32, kernel32 = _clipboard_api()
    data = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(data)
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
    if not handle:
        raise OSError("No hay memoria para copiar al portapapeles.")
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        kernel32.GlobalFree(handle)
        raise OSError("No se pudo preparar la copia al portapapeles.")
    ctypes.memmove(pointer, data, size)
    kernel32.GlobalUnlock(handle)
    _open_clipboard(user32)
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)  # si tiene éxito, el bloque pasa a ser del sistema
            raise OSError("No se pudo escribir en el portapapeles.")
    finally:
        user32.CloseClipboard()


class WindowDialogs:
    """`NativeDialogs` del contrato: selectores de la ventana y portapapeles de Windows."""

    def __init__(self, window_getter: Callable[[], object]) -> None:
        self._window_getter = window_getter

    def _pick(self, kind: int, **options: object) -> str | None:
        picked = self._window_getter().create_file_dialog(kind, **options)
        return str(picked[0]) if picked else None

    def folder(self) -> str | None:
        """Carpeta elegida; `None` si se cancela."""
        return self._pick(webview.FileDialog.FOLDER)

    def image(self) -> str | None:
        """Imagen elegida; `None` si se cancela."""
        return self._pick(webview.FileDialog.OPEN, file_types=IMAGE_FILE_TYPES)

    def clipboard_get(self) -> str:
        return _read_clipboard()

    def clipboard_set(self, text: str) -> None:
        _write_clipboard(text)

    def cookies(self, urls: list[str]) -> list[CookieRecord]:
        """Cookies del perfil de joseante para cada URL; sin ventana, lista vacía."""
        webview_object = self._core_webview()
        if webview_object is None:
            return []
        records: list[CookieRecord] = []
        for url in urls:
            records.extend(_read_cookies(webview_object, url))
        return records

    def login(
        self, site_url: str, title: str, on_closed: Callable[[], None]
    ) -> None:
        """Abre una ventana con el perfil de joseante para iniciar sesión."""
        window = webview.create_window(
            f"Inicia sesión en {title} y cierra esta ventana",
            url=site_url,
            width=LOGIN_WINDOW_SIZE[0],
            height=LOGIN_WINDOW_SIZE[1],
        )

        def closed() -> None:
            try:
                on_closed()
            except Exception:
                log.exception("Falló el cierre de la ventana de inicio de sesión")

        window.events.closed += closed

    def logout(self, urls: list[str]) -> None:
        """Borra las cookies de esas URLs en el perfil de joseante."""
        webview_object = self._core_webview()
        if webview_object is None:
            return
        for url in urls:
            _delete_cookies(webview_object, url)

    def notify(self, title: str, text: str) -> None:
        """Muestra una notificación del sistema con el icono de la app."""
        if os.name != "nt":
            return
        webview_object = self._core_webview()
        if webview_object is None:
            return
        handle = _window_handle(self._window_getter())
        _notify(webview_object, handle, title, text)

    def active(self) -> bool:
        """`True` si la ventana de joseante tiene el foco."""
        handle = _window_handle(self._window_getter())
        return bool(handle) and _foreground_window() == handle

    def _core_webview(self) -> object | None:
        """Objeto WebView2 de la ventana principal; `None` fuera de Windows."""
        if os.name != "nt":
            return None
        window = self._window_getter()
        native = getattr(window, "native", None) if window is not None else None
        # CoreWebView2 solo se puede tocar en el hilo de la interfaz: aquí no se mira.
        return getattr(native, "webview", None)


def _read_cookies(webview_object: object, url: str) -> list[CookieRecord]:
    """Lee las cookies de `url` en el hilo de la interfaz, con tiempo máximo."""
    from System import Action, Func, Type
    from System.Collections.Generic import List
    from System.Threading.Tasks import Task
    from Microsoft.Web.WebView2.Core import CoreWebView2Cookie

    done = threading.Event()
    records: list[CookieRecord] = []

    def finished(task: object) -> None:
        def parse() -> None:
            try:
                records.extend(_cookie_record(cookie) for cookie in task.Result)
            finally:
                done.set()

        webview_object.BeginInvoke(Func[Type](parse))

    def start() -> None:
        core = webview_object.CoreWebView2
        if core is None:  # la vista aún no ha arrancado
            done.set()
            return
        task = core.CookieManager.GetCookiesAsync(url)
        task.ContinueWith(Action[Task[List[CoreWebView2Cookie]]](finished))

    webview_object.BeginInvoke(Func[Type](start))
    if not done.wait(COOKIES_WAIT_SECONDS):
        log.warning("Las cookies de %s no llegaron en %s s", url, COOKIES_WAIT_SECONDS)
    return records


def _cookie_record(cookie: object) -> CookieRecord:
    """Convierte una `CoreWebView2Cookie` en `CookieRecord`."""
    from System import DateTime

    if cookie.IsSession:
        expires = 0
    else:
        epoch = DateTime(1970, 1, 1)
        expires = int((cookie.Expires - epoch).TotalSeconds)
    return CookieRecord(
        domain=str(cookie.Domain),
        path=str(cookie.Path),
        secure=bool(cookie.IsSecure),
        expires=expires,
        name=str(cookie.Name),
        value=str(cookie.Value),
        http_only=bool(cookie.IsHttpOnly),
    )


def _delete_cookies(webview_object: object, url: str) -> None:
    """Borra las cookies de `url` en el hilo de la interfaz."""
    from System import Action, Func, Type
    from System.Collections.Generic import List
    from System.Threading.Tasks import Task
    from Microsoft.Web.WebView2.Core import CoreWebView2Cookie

    done = threading.Event()

    def finished(task: object) -> None:
        def drop() -> None:
            try:
                manager = webview_object.CoreWebView2.CookieManager
                for cookie in task.Result:
                    manager.DeleteCookie(cookie)
            finally:
                done.set()

        webview_object.BeginInvoke(Func[Type](drop))

    def start() -> None:
        core = webview_object.CoreWebView2
        if core is None:  # la vista aún no ha arrancado
            done.set()
            return
        task = core.CookieManager.GetCookiesAsync(url)
        task.ContinueWith(Action[Task[List[CoreWebView2Cookie]]](finished))

    webview_object.BeginInvoke(Func[Type](start))
    if not done.wait(COOKIES_WAIT_SECONDS):
        log.warning("No se pudieron borrar las cookies de %s", url)


def _foreground_window() -> int:
    """HWND de la ventana en primer plano; 0 si no se puede saber."""
    try:
        return int(ctypes.windll.user32.GetForegroundWindow())
    except (AttributeError, OSError):
        return 0


def _bring_to_front(handle: int) -> None:
    """Restaura la ventana si está minimizada y la trae al frente."""
    if not handle:
        return
    user32 = ctypes.windll.user32
    user32.ShowWindow(handle, SW_RESTORE)
    user32.SetForegroundWindow(handle)


def _notify(
    webview_object: object, window_handle: int, title: str, text: str
) -> None:
    """Crea el globo del sistema en el hilo de la interfaz y lo libera solo.

    Lo que no depende del hilo se prepara aquí; un fallo dentro de la interfaz
    se guarda, se limpia el icono y se relanza para que el controller lo anote.
    """
    from System import Func, Type
    from System.Drawing import Icon
    from System.Windows.Forms import NotifyIcon, ToolTipIcon

    icon = NotifyIcon()
    icon.Icon = Icon(str(icon_path()))
    state = {"done": False, "error": None}
    ready = threading.Event()

    def cleanup() -> None:
        if state["done"]:
            return
        state["done"] = True
        try:
            icon.Visible = False
        except Exception:
            pass
        try:
            icon.Dispose()
        except Exception:
            pass

    def clicked(sender: object, args: object) -> None:
        _bring_to_front(window_handle)
        cleanup()

    def closed(sender: object, args: object) -> None:
        cleanup()

    def start() -> None:
        try:
            icon.Text = title[:NOTIFY_TEXT_MAX]
            icon.BalloonTipClicked += clicked
            icon.BalloonTipClosed += closed
            icon.Visible = True
            icon.ShowBalloonTip(
                NOTIFY_SECONDS * 1000, title, text, ToolTipIcon.Info
            )

            def later() -> None:
                webview_object.BeginInvoke(Func[Type](cleanup))

            timer = threading.Timer(NOTIFY_SECONDS, later)
            timer.daemon = True
            timer.start()
        except Exception as exc:
            state["error"] = exc
            cleanup()
        finally:
            ready.set()

    try:
        webview_object.BeginInvoke(Func[Type](start))
    except Exception:
        cleanup()
        raise
    if not ready.wait(NOTIFY_WAIT_SECONDS):
        cleanup()
        raise TimeoutError("La notificación de Windows no llegó a prepararse.")
    if state["error"] is not None:
        raise state["error"]


def _init_com_apartment() -> None:
    """Prepara COM en el hilo actual: el objeto de la barra de tareas vive en él."""
    import comtypes

    comtypes.CoInitialize()


class TaskbarThread:
    """Barra de tareas con un hilo COM propio: el controller la llama desde cualquier hilo."""

    def __init__(
        self,
        progress_factory: Callable[[], taskbar_module.TaskbarProgress],
        init_thread: Callable[[], None] = _init_com_apartment,
    ) -> None:
        self._factory = progress_factory
        self._init_thread = init_thread
        self._calls: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def set_state(self, state: str) -> None:
        self._calls.put(("set_state", (state,)))

    def set_paused(self) -> None:
        self._calls.put(("set_paused", ()))

    def set_value(self, fraction: float) -> None:
        self._calls.put(("set_value", (fraction,)))

    def clear(self) -> None:
        self._calls.put(("clear", ()))

    def stop(self) -> None:
        """Atiende lo pendiente y termina el hilo."""
        self._calls.put(None)
        self._thread.join(THREAD_STOP_SECONDS)

    def _run(self) -> None:
        try:
            self._init_thread()
            progress = self._factory()
        except Exception:
            log.exception("La barra de tareas no está disponible")
            return
        while (call := self._calls.get()) is not None:
            method, args = call
            try:
                getattr(progress, method)(*args)
            except Exception:
                log.exception("Falló %s de la barra de tareas", method)


def _window_handle(window: object) -> int:
    """HWND de la ventana de pywebview; 0 mientras no existe."""
    native = getattr(window, "native", None)
    return native.Handle.ToInt64() if native is not None else 0


def _feed_urls(
    enqueue: Callable[[str], object],
    initial_url: str,
    url_queue: queue.Queue | None,
    stop: threading.Event,
) -> None:
    """Pasa al controller la URL de arranque y las de lanzamientos posteriores."""
    if initial_url:
        enqueue(initial_url)
    if url_queue is None:
        return
    while not stop.is_set():
        try:
            url = url_queue.get(timeout=URL_POLL_SECONDS)
        except queue.Empty:
            continue
        enqueue(url)


def _assets_dir() -> Path:
    """`assets` del paquete: `sys._MEIPASS` en el exe, la raíz del repo en desarrollo."""
    bundle = getattr(sys, "_MEIPASS", None)
    base = Path(bundle) if bundle else Path(__file__).resolve().parent.parent
    return base / "assets"


def ui_dir() -> Path:
    """Carpeta con `index.html`, `app.js`, `app.css` y fuentes."""
    return _assets_dir() / "ui"


def icon_path() -> Path:
    """Icono de la ventana."""
    return _assets_dir() / "icono.ico"


def webview2_installed() -> bool:
    """`True` si el registro dice que hay WebView2, en cualquiera de sus canales."""
    for hive, base in _WEBVIEW2_KEYS:
        for client in _WEBVIEW2_CLIENTS:
            try:
                with winreg.OpenKey(hive, rf"{base}\{client}") as key:
                    version, _ = winreg.QueryValueEx(key, "pv")
            except OSError:
                continue
            if version and version != "0.0.0.0":
                return True
    return False


def _opening_size() -> tuple[int, int]:
    """Tamaño de apertura, recortado al área útil de pantallas más pequeñas."""
    metrics = ctypes.windll.user32.GetSystemMetrics
    return (
        max(WINDOW_MIN_SIZE[0], min(WINDOW_WIDTH, metrics(SM_CXFULLSCREEN))),
        max(WINDOW_MIN_SIZE[1], min(WINDOW_HEIGHT, metrics(SM_CYFULLSCREEN))),
    )


def show_fatal(text: str) -> None:
    """Aviso nativo para lo que impide abrir la ventana: el exe no tiene consola."""
    ctypes.windll.user32.MessageBoxW(None, text, WINDOW_TITLE, MB_ICONERROR)


def _test_window_options() -> dict[str, object]:
    """Opciones de ventana para las pruebas del exe; vacío en uso normal."""
    if not os.environ.get(HIDDEN_WINDOW_ENV):
        return {}
    return {"hidden": True, "focus": False, "x": OFFSCREEN_POSITION, "y": OFFSCREEN_POSITION}


def _deliver_to(window: object, events: list[dict]) -> None:
    """Entrega `events` a la vista; `close` (cerrar al terminar) cierra la ventana.

    `json.dumps` escapa lo no ASCII: la cadena es JS válido.
    """
    for_view = [event for event in events if event.get("type") != CLOSE_EVENT]
    if for_view:
        window.evaluate_js(f"window.joseante.apply({json.dumps(for_view)})")
    if len(for_view) < len(events):
        window.destroy()


def run_gui(
    initial_url: str,
    app_config: Config,
    config_path: Path,
    url_queue: queue.Queue | None = None,
) -> int:
    """Crea la ventana, llama a `webview.start` y devuelve 0 al cerrar; 1 si falta WebView2."""
    if not webview2_installed():
        show_fatal(WEBVIEW2_MISSING)
        return 1

    from .controller import Controller

    window: object = None
    pump = EventPump(
        lambda events: _deliver_to(window, events),
        on_recovered=lambda: controller.resend_dialogs(),
    )
    taskbar = TaskbarThread(
        lambda: taskbar_module.TaskbarProgress(lambda: _window_handle(window))
    )
    player = player_module.Player(
        on_state=lambda token, state, detail: controller.on_player_state(
            token, state, detail
        )
    )
    tools_ready = threading.Event()
    controller = Controller(
        app_config,
        config_path,
        pump.emit,
        WindowDialogs(lambda: window),
        taskbar,
        player,
        tools_ready=tools_ready,
    )

    def install_tools() -> None:
        result = None
        try:
            result = tools.ensure_tools(data_dir(), controller.log_tools)
        finally:
            ok = getattr(result, "ok", result)
            failures = tuple(getattr(result, "failures", ()))
            controller.tools_finished(bool(ok), failures)
            tools_ready.set()
            refresh = getattr(controller, "refresh_encoder", None)
            if refresh is not None:
                refresh()

    threading.Thread(target=install_tools, daemon=True).start()

    stop_feed = threading.Event()
    feed_started = threading.Event()

    def on_ready() -> None:
        pump.start()
        if not feed_started.is_set():
            feed_started.set()
            threading.Thread(
                target=_feed_urls,
                args=(controller.enqueue_url, initial_url, url_queue, stop_feed),
                daemon=True,
            ).start()

    def on_closing() -> None:
        stop_feed.set()
        pump.stop()
        controller.close()

    width, height = _opening_size()
    window = webview.create_window(
        WINDOW_TITLE,
        url=str(ui_dir() / UI_INDEX),
        js_api=Api(controller, on_ready),
        width=width,
        height=height,
        min_size=WINDOW_MIN_SIZE,
        background_color=WINDOW_BACKGROUND,
        **_test_window_options(),
    )
    window.events.closing += on_closing
    webview.start(
        gui=WEB_ENGINE,
        icon=str(icon_path()),
        private_mode=False,
        storage_path=str(data_dir() / BROWSER_DIR_NAME),
    )
    taskbar.stop()
    return 0
