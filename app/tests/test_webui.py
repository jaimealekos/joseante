"""Pruebas de webui: entrega de eventos, Api, lo nativo y arranque de la ventana.

Ninguna abre una ventana: `webview`, el controller y los avisos se sustituyen.
"""

import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from joseante import webui

WAIT_SECONDS = 5.0
REPO = Path(__file__).resolve().parent.parent


class Recorder:
    """`deliver` de prueba: guarda cada entrega y el hilo que la hizo."""

    def __init__(self) -> None:
        self.batches: list[list[dict]] = []
        self.threads: set[int] = set()
        self.arrived = threading.Event()

    def __call__(self, events: list[dict]) -> None:
        self.batches.append(events)
        self.threads.add(threading.get_ident())
        self.arrived.set()


def track(index: int, value: int = 0) -> dict:
    return {"type": "track", "index": index, "bytes": value}


def run_pump(events: list[dict], interval: float = 0.01) -> Recorder:
    """Emite `events` de golpe, deja que el hilo entregue y lo para."""
    recorder = Recorder()
    pump = webui.EventPump(recorder, interval)
    for event in events:
        pump.emit(event)
    pump.start()
    assert recorder.arrived.wait(WAIT_SECONDS)
    pump.stop()
    return recorder


def test_flush_interval_is_the_one_of_the_contract():
    assert webui.UI_FLUSH_MS == 100


def test_thousand_tracks_of_a_row_give_one_delivery_with_the_last():
    recorder = run_pump([track(3, value) for value in range(1000)])

    assert recorder.batches == [[track(3, 999)]]


def test_tracks_of_different_rows_are_not_merged():
    recorder = run_pump([track(1, 1), track(2, 2), track(1, 3)])

    assert recorder.batches == [[track(2, 2), track(1, 3)]]


def test_only_the_last_progress_is_delivered():
    first = {"type": "progress", "fraction": 0.1}
    last = {"type": "progress", "fraction": 0.9}

    assert run_pump([first, last]).batches == [[last]]


def test_other_events_are_all_delivered_in_order():
    events = [
        {"type": "log", "text": "uno"},
        {"type": "log", "text": "uno"},
        {"type": "state", "state": "running"},
        {"type": "dialog", "id": 1},
        {"type": "dialog_close", "id": 1},
    ]

    assert run_pump(events).batches == [events]


def test_a_new_job_is_not_overtaken_by_a_track_of_the_previous_one():
    old, job, new = track(0, 1), {"type": "job", "kind": "music"}, track(0, 2)

    assert run_pump([old, job, new]).batches == [[job, new]]


def test_delivery_happens_in_one_thread_that_is_not_the_caller():
    recorder = Recorder()
    pump = webui.EventPump(recorder, 0.005)
    pump.start()
    workers = [
        threading.Thread(target=pump.emit, args=({"type": "log", "n": n},))
        for n in range(20)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    deadline = time.monotonic() + WAIT_SECONDS
    while sum(map(len, recorder.batches)) < 20 and time.monotonic() < deadline:
        time.sleep(0.005)
    pump.stop()

    assert sum(map(len, recorder.batches)) == 20
    assert len(recorder.threads) == 1
    assert threading.get_ident() not in recorder.threads


def test_deliveries_are_at_least_an_interval_apart():
    stamps: list[float] = []
    pump = webui.EventPump(lambda _events: stamps.append(time.monotonic()), 0.05)
    pump.start()
    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline:
        pump.emit({"type": "log"})
        time.sleep(0.001)
    pump.stop()

    gaps = [after - before for before, after in zip(stamps, stamps[1:])]
    assert gaps
    assert min(gaps) >= 0.04


def failing_times(times, recorder):
    """Entrega que falla las `times` primeras veces y luego pasa a `recorder`."""
    attempts = []

    def deliver(events):
        attempts.append(list(events))
        if len(attempts) <= times:
            raise RuntimeError("la vista no contesta")
        recorder(events)

    deliver.attempts = attempts
    return deliver


def test_a_failed_delivery_is_retried_without_losing_the_batch():
    recorder = Recorder()
    deliver = failing_times(2, recorder)
    pump = webui.EventPump(deliver, 0.005)
    pump.start()
    pump.emit({"type": "log", "n": 1})
    pump.emit({"type": "dialog", "id": 7})
    assert recorder.arrived.wait(WAIT_SECONDS)
    pump.stop()

    assert recorder.batches[0] == [{"type": "log", "n": 1}, {"type": "dialog", "id": 7}]
    assert len(deliver.attempts) == 3


def test_a_retried_batch_goes_before_what_is_new_and_keeps_the_last_of_a_row():
    recorder = Recorder()
    release = threading.Event()
    entered = threading.Event()
    first = []

    def deliver(events):
        if not first:
            first.append(events)
            entered.set()
            assert release.wait(WAIT_SECONDS)
            raise RuntimeError("la vista no contesta")
        recorder(events)

    pump = webui.EventPump(deliver, 0.005)
    pump.start()
    pump.emit(track(1, 10))
    pump.emit({"type": "log", "n": 1})
    assert entered.wait(WAIT_SECONDS)
    pump.emit({"type": "log", "n": 2})
    pump.emit(track(1, 20))
    release.set()
    assert recorder.arrived.wait(WAIT_SECONDS)
    pump.stop()

    assert recorder.batches[0] == [
        {"type": "log", "n": 1},
        {"type": "log", "n": 2},
        track(1, 20),
    ]


def test_after_the_attempt_limit_the_batch_is_dropped_and_recovery_is_announced(
    monkeypatch, caplog
):
    monkeypatch.setattr(webui, "DELIVERY_ATTEMPTS", 3)
    recorder = Recorder()
    deliver = failing_times(3, recorder)
    recovered = threading.Event()
    calls = []

    def on_recovered():
        calls.append(len(recorder.batches))
        recovered.set()

    pump = webui.EventPump(deliver, 0.005, on_recovered=on_recovered)
    pump.start()
    pump.emit({"type": "log", "n": 1})
    while len(deliver.attempts) < 3:
        time.sleep(0.001)
    time.sleep(0.05)
    assert len(deliver.attempts) == 3, "reintenta más allá del tope"
    assert calls == [], "aún no ha vuelto a entregar nada"

    pump.emit({"type": "log", "n": 2})
    assert recovered.wait(WAIT_SECONDS)
    pump.emit({"type": "log", "n": 3})
    while len(recorder.batches) < 2:
        time.sleep(0.001)
    pump.stop()

    assert recorder.batches == [[{"type": "log", "n": 2}], [{"type": "log", "n": 3}]]
    assert calls == [1], "se avisa una sola vez, tras la primera entrega correcta"
    assert "Se descartan 1 eventos" in caplog.text


def test_stop_says_when_the_delivery_thread_does_not_end(monkeypatch, caplog):
    monkeypatch.setattr(webui, "THREAD_STOP_SECONDS", 0.01)
    entered = threading.Event()
    release = threading.Event()

    def deliver(_events):
        entered.set()
        release.wait(WAIT_SECONDS)

    pump = webui.EventPump(deliver, 0.005)
    pump.start()
    pump.emit({"type": "log", "n": 1})
    assert entered.wait(WAIT_SECONDS)
    pump.stop()
    release.set()

    assert "El hilo de entrega no paró" in caplog.text


def test_nothing_is_delivered_after_stop():
    recorder = Recorder()
    pump = webui.EventPump(recorder, 0.005)
    pump.start()
    pump.stop()
    pump.emit({"type": "log"})
    time.sleep(0.03)

    assert recorder.batches == []


def test_start_twice_keeps_one_thread():
    recorder = Recorder()
    pump = webui.EventPump(recorder, 0.005)
    pump.start()
    thread = pump._thread
    pump.start()
    same = pump._thread is thread
    pump.stop()

    assert same


# --- Api --------------------------------------------------------------------


class FakeController:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def method(*args):
            self.calls.append((name, args))
            return {"called": name}

        return method


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("set_option", ("output_dir", "D:/x")),
        ("set_sources", (["soulseek"], [])),
        ("set_url", ("https://a",)),
        ("inspect", ("https://a",)),
        ("paste", ()),
        ("submit", ("https://a", "all")),
        ("submit", ("https://a", "")),
        ("remove_queued", (2,)),
        ("cancel", ()),
        ("browse_folder", ()),
        ("open_folder", ()),
        ("open_source", (3,)),
        ("open_track_file", (3,)),
        ("open_track_folder", (3,)),
        ("open_result_file", (0,)),
        ("history", ()),
        ("open_history", (1,)),
        ("retry_failed", ()),
        ("update_tools", ()),
        ("copy_log", ()),
        ("test_soulseek", ()),
        ("activate_bookmark", ()),
        ("show_welcome", ()),
        ("open_repository", ()),
        ("answer", (7, {"artist": "a"})),
        ("choose_image", (7,)),
        ("play", ("original", 1, 0)),
        ("stop_player", ()),
    ],
)
def test_api_delegates_with_the_same_name_and_arguments(method, args):
    controller = FakeController()
    api = webui.Api(controller, lambda: None)

    assert getattr(api, method)(*args) == {"called": method}
    assert controller.calls == [(method, args)]


def test_api_ready_returns_the_snapshot_and_then_opens_delivery():
    order = []

    class Controller:
        def ready(self):
            order.append("snapshot")
            return {"state": "idle"}

    api = webui.Api(Controller(), lambda: order.append("open"))

    assert api.ready() == {"state": "idle"}
    assert order == ["snapshot", "open"]


def test_api_never_raises_and_returns_the_error_text():
    class Controller:
        def cancel(self):
            raise ValueError("no se puede cancelar")

    api = webui.Api(Controller(), lambda: None)

    assert api.cancel() == {"error": "no se puede cancelar"}


def test_api_error_without_message_still_says_what_failed():
    class Controller:
        def cancel(self):
            raise KeyError

    assert webui.Api(Controller(), lambda: None).cancel() == {"error": "KeyError"}


def test_api_returns_json_when_the_controller_returns_nothing():
    class Controller:
        def cancel(self):
            return None

    assert webui.Api(Controller(), lambda: None).cancel() == {}


# --- Lo nativo --------------------------------------------------------------


class FakeWindow:
    def __init__(self, picked):
        self.picked = picked
        self.calls = []

    def create_file_dialog(self, kind, **options):
        self.calls.append((kind, options))
        return self.picked


def test_folder_uses_the_native_folder_dialog():
    window = FakeWindow(("D:/musica",))

    assert webui.WindowDialogs(lambda: window).folder() == "D:/musica"
    assert window.calls == [(webui.webview.FileDialog.FOLDER, {})]


def test_image_uses_the_native_open_dialog_with_image_types():
    window = FakeWindow(("D:/a.png",))

    assert webui.WindowDialogs(lambda: window).image() == "D:/a.png"
    assert window.calls == [
        (webui.webview.FileDialog.OPEN, {"file_types": webui.IMAGE_FILE_TYPES})
    ]


@pytest.mark.parametrize("picked", [None, ()])
def test_cancelling_a_native_dialog_gives_none(picked):
    dialogs = webui.WindowDialogs(lambda: FakeWindow(picked))

    assert dialogs.folder() is None
    assert dialogs.image() is None


def test_active_compares_the_foreground_window(monkeypatch):
    handle = SimpleNamespace(ToInt64=lambda: 42)
    window = SimpleNamespace(native=SimpleNamespace(Handle=handle))
    dialogs = webui.WindowDialogs(lambda: window)

    monkeypatch.setattr(webui, "_foreground_window", lambda: 42)
    assert dialogs.active() is True
    monkeypatch.setattr(webui, "_foreground_window", lambda: 7)
    assert dialogs.active() is False


def test_active_without_a_window_is_false():
    assert webui.WindowDialogs(lambda: None).active() is False


def test_notify_without_a_window_does_nothing():
    webui.WindowDialogs(lambda: None).notify("joseante", "hola")


def test_notify_reports_errors_from_the_interface_thread(monkeypatch):
    class Boom(Exception):
        pass

    class Event:
        def __iadd__(self, handler):
            return self

    class FakeIcon:
        def __init__(self, path):
            self.path = path

        def Dispose(self):
            pass

    class FakeNotify:
        last = None

        def __init__(self):
            self.disposed = False
            self.Visible = False
            self.BalloonTipClicked = Event()
            self.BalloonTipClosed = Event()
            FakeNotify.last = self

        def ShowBalloonTip(self, *args):
            raise Boom("sin globo")

        def Dispose(self):
            self.disposed = True

    class Func:
        def __getitem__(self, kind):
            return lambda function: function

    monkeypatch.setitem(
        sys.modules,
        "System",
        SimpleNamespace(Func=Func(), Type=object),
    )
    monkeypatch.setitem(
        sys.modules, "System.Drawing", SimpleNamespace(Icon=FakeIcon)
    )
    monkeypatch.setitem(
        sys.modules,
        "System.Windows.Forms",
        SimpleNamespace(NotifyIcon=FakeNotify, ToolTipIcon=SimpleNamespace(Info=0)),
    )
    webview = SimpleNamespace(BeginInvoke=lambda function: function())

    with pytest.raises(Boom):
        webui._notify(webview, 0, "joseante", "texto")

    assert FakeNotify.last.disposed is True




# Estación de ventanas propia: su portapapeles no es el del escritorio del usuario.
_CLIPBOARD_ROUNDTRIP = """
import ctypes, sys
user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.CreateWindowStationW.restype = ctypes.c_void_p
user32.CreateWindowStationW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
user32.SetProcessWindowStation.argtypes = [ctypes.c_void_p]
station = user32.CreateWindowStationW(None, 0, 0x37F, None)
assert station and user32.SetProcessWindowStation(station), "sin estación de ventanas propia"
from joseante import webui
dialogs = webui.WindowDialogs(lambda: None)
assert dialogs.clipboard_get() == "", "la estación nueva debe empezar vacía"
dialogs.clipboard_set("Rosalía · 18,5 MB ✓")
assert dialogs.clipboard_get() == "Rosalía · 18,5 MB ✓"
dialogs.clipboard_set("")
assert dialogs.clipboard_get() == ""
"""


def test_clipboard_roundtrip_in_a_private_window_station():
    done = subprocess.run(
        [sys.executable, "-c", _CLIPBOARD_ROUNDTRIP],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == 0, done.stderr


def test_busy_clipboard_says_what_to_do(monkeypatch):
    monkeypatch.setattr(webui, "CLIPBOARD_RETRY_SECONDS", 0)
    user32 = SimpleNamespace(OpenClipboard=lambda _hwnd: 0)

    with pytest.raises(OSError, match="ocupado por otro programa"):
        webui._open_clipboard(user32)


def test_taskbar_thread_runs_every_call_in_its_own_thread():
    seen = []

    class Progress:
        def __getattr__(self, name):
            return lambda *args: seen.append((name, args, threading.get_ident()))

    bar = webui.TaskbarThread(Progress, init_thread=lambda: None)
    bar.set_state("running")
    bar.set_paused()
    bar.set_value(0.5)
    bar.clear()
    bar.stop()

    assert [(name, args) for name, args, _ in seen] == [
        ("set_state", ("running",)),
        ("set_paused", ()),
        ("set_value", (0.5,)),
        ("clear", ()),
    ]
    assert {thread for _, _, thread in seen} == {seen[0][2]}
    assert seen[0][2] != threading.get_ident()


def test_taskbar_thread_logs_a_failed_call_and_attends_the_next(caplog):
    seen = []

    class Progress:
        def set_value(self, fraction):
            raise OSError("COM caído")

        def set_paused(self):
            seen.append("paused")

    bar = webui.TaskbarThread(Progress, init_thread=lambda: None)
    bar.set_value(0.5)
    bar.set_paused()
    bar.stop()

    assert seen == ["paused"]
    assert "Falló set_value de la barra de tareas" in caplog.text


def test_taskbar_thread_survives_without_com():
    def broken():
        raise OSError("sin COM")

    bar = webui.TaskbarThread(lambda: None, init_thread=broken)
    bar.set_value(0.5)
    bar.stop()


def test_window_handle_is_zero_until_the_window_exists():
    assert webui._window_handle(SimpleNamespace(native=None)) == 0
    native = SimpleNamespace(Handle=SimpleNamespace(ToInt64=lambda: 1234))
    assert webui._window_handle(SimpleNamespace(native=native)) == 1234


def test_view_files_come_from_assets_in_development():
    assert webui.ui_dir() == REPO / "assets" / "ui"
    assert (webui.ui_dir() / webui.UI_INDEX).is_file()
    assert webui.icon_path() == REPO / "assets" / "icono.ico"


def test_view_files_come_from_meipass_in_the_exe(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)

    assert webui.ui_dir() == tmp_path / "assets" / "ui"
    assert webui.icon_path() == tmp_path / "assets" / "icono.ico"


def test_events_reach_the_page_as_a_call_to_apply():
    scripts = []
    window = SimpleNamespace(evaluate_js=scripts.append)

    webui._deliver_to(window, [{"type": "log", "text": "«ñ»\u2028"}])

    assert scripts == [
        'window.joseante.apply([{"type": "log", "text": "\\u00ab\\u00f1\\u00bb\\u2028"}])'
    ]


# --- Arranque ---------------------------------------------------------------


class FakeEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self


class FakeWebview:
    """Sustituye al módulo `webview`: guarda lo pedido y simula el ciclo de la ventana."""

    FileDialog = SimpleNamespace(FOLDER=20, OPEN=10)

    def __init__(self):
        self.window = SimpleNamespace(
            events=SimpleNamespace(closing=FakeEvent()), scripts=[]
        )
        self.window.evaluate_js = self.window.scripts.append
        self.create_args = None
        self.start_args = None
        self.on_start = lambda api: None

    def create_window(self, title, **kwargs):
        self.create_args = {"title": title, **kwargs}
        return self.window

    def start(self, **kwargs):
        self.start_args = kwargs
        self.on_start(self.create_args["js_api"])
        for handler in self.window.events.closing.handlers:
            handler()


class StubController:
    last = None

    def __init__(self, config, config_path, emit, dialogs, taskbar, player, tools_ready=None):
        self.args = SimpleNamespace(
            config=config,
            config_path=config_path,
            emit=emit,
            dialogs=dialogs,
            taskbar=taskbar,
            player=player,
            tools_ready=tools_ready,
        )
        self.submitted = []
        self.closed = threading.Event()
        self.player_states = []
        self.tool_logs = []
        self.tools_results = []
        StubController.last = self

    def log_tools(self, text, level):
        self.tool_logs.append((text, level))

    def tools_finished(self, ok, failures=()):
        self.tools_results.append((ok, tuple(failures)))

    def ready(self):
        return {"state": "idle"}

    def enqueue_url(self, url):
        self.submitted.append(url)

    def close(self):
        self.closed.set()

    def on_player_state(self, token, state, detail):
        self.player_states.append((token, state, detail))


@pytest.fixture
def host(monkeypatch):
    fake = FakeWebview()
    monkeypatch.setattr(webui, "webview", fake)
    monkeypatch.setattr(webui, "webview2_installed", lambda: True)
    monkeypatch.setattr(webui, "data_dir", lambda: Path("DATOS"))
    monkeypatch.setitem(
        sys.modules,
        "joseante.controller",
        SimpleNamespace(Controller=StubController),
    )
    monkeypatch.setattr(
        webui, "TaskbarThread", lambda factory: SimpleNamespace(stop=lambda: None)
    )
    monkeypatch.setattr(webui.tools, "ensure_tools", lambda folder, log: True)
    return fake


def test_run_gui_asks_for_the_window_of_the_contract(host, monkeypatch):
    monkeypatch.setattr(webui, "_opening_size", lambda: (1616, 1219))
    assert webui.run_gui("", "CONFIG", "RUTA") == 0

    args = host.create_args
    assert (args["width"], args["height"]) == (1616, 1219)
    assert args["min_size"] == (1056, 883)
    assert args["background_color"] == "#0B110D"
    assert args["url"] == str(REPO / "assets" / "ui" / "index.html")
    assert isinstance(args["js_api"], webui.Api)
    assert host.start_args["gui"] == "edgechromium"
    assert host.start_args["icon"] == str(REPO / "assets" / "icono.ico")
    assert host.start_args["private_mode"] is False
    assert host.start_args["storage_path"] == str(Path("DATOS") / "navegador")


def test_the_window_is_visible_unless_the_test_variable_is_set(host, monkeypatch):
    monkeypatch.delenv(webui.HIDDEN_WINDOW_ENV, raising=False)
    webui.run_gui("", "CONFIG", "RUTA")
    assert "hidden" not in host.create_args

    monkeypatch.setenv(webui.HIDDEN_WINDOW_ENV, "1")
    webui.run_gui("", "CONFIG", "RUTA")
    assert host.create_args["hidden"] is True
    assert host.create_args["focus"] is False


def test_tools_are_installed_in_the_data_folder(host, monkeypatch):
    folders = []
    monkeypatch.setattr(
        webui.tools, "ensure_tools", lambda folder, log: folders.append(folder) or True
    )

    webui.run_gui("", "CONFIG", "RUTA")

    assert folders == [Path("DATOS")]
    assert StubController.last.tools_results == [(True, ())]


def test_the_tools_result_reaches_the_controller(host, monkeypatch):
    result = webui.tools.ToolsResult(False, (("ffmpeg", "sin red"),))
    monkeypatch.setattr(webui.tools, "ensure_tools", lambda folder, log: result)

    webui.run_gui("", "CONFIG", "RUTA")

    assert StubController.last.tools_results == [(False, (("ffmpeg", "sin red"),))]


def test_run_gui_builds_the_controller_with_the_signature_of_the_contract(host):
    webui.run_gui("", "CONFIG", "RUTA")

    args = StubController.last.args
    assert (args.config, args.config_path) == ("CONFIG", "RUTA")
    assert isinstance(args.dialogs, webui.WindowDialogs)
    assert isinstance(args.tools_ready, threading.Event)


def test_without_webview2_says_what_is_missing_and_where_without_window(
    monkeypatch, host
):
    shown = []
    monkeypatch.setattr(webui, "webview2_installed", lambda: False)
    monkeypatch.setattr(webui, "show_fatal", shown.append)

    assert webui.run_gui("", "CONFIG", "RUTA") == 1

    assert host.create_args is None
    assert len(shown) == 1
    assert "WebView2" in shown[0]
    assert "https://" in shown[0]


def test_webview2_detection_reads_the_registry(monkeypatch):
    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def missing(_hive, _path):
        raise OSError("no existe")

    monkeypatch.setattr(webui.winreg, "OpenKey", missing)
    assert webui.webview2_installed() is False

    monkeypatch.setattr(webui.winreg, "OpenKey", lambda _hive, _path: Key())
    monkeypatch.setattr(webui.winreg, "QueryValueEx", lambda _k, _n: ("156.0.1", 1))
    assert webui.webview2_installed() is True

    monkeypatch.setattr(webui.winreg, "QueryValueEx", lambda _k, _n: ("0.0.0.0", 1))
    assert webui.webview2_installed() is False


def test_initial_url_is_submitted_only_after_the_view_is_ready(host):
    before = []

    def lifecycle(api):
        before.append(list(StubController.last.submitted))
        api.ready()
        deadline = time.monotonic() + WAIT_SECONDS
        while not StubController.last.submitted and time.monotonic() < deadline:
            time.sleep(0.005)

    host.on_start = lifecycle
    webui.run_gui("https://uno", "CONFIG", "RUTA")

    assert before == [[]]
    assert StubController.last.submitted == ["https://uno"]


def test_urls_of_later_launches_are_submitted_after_ready(host):
    urls = queue.Queue()
    urls.put("https://dos")

    def lifecycle(api):
        api.ready()
        deadline = time.monotonic() + WAIT_SECONDS
        while not StubController.last.submitted and time.monotonic() < deadline:
            time.sleep(0.005)

    host.on_start = lifecycle
    webui.run_gui("", "CONFIG", "RUTA", urls)

    assert StubController.last.submitted == ["https://dos"]


def test_events_are_delivered_only_after_ready(host):
    delivered = {}

    def lifecycle(api):
        StubController.last.args.emit({"type": "log", "text": "uno"})
        time.sleep(3 * webui.UI_FLUSH_MS / 1000)
        delivered["before"] = list(host.window.scripts)
        api.ready()
        deadline = time.monotonic() + WAIT_SECONDS
        while not host.window.scripts and time.monotonic() < deadline:
            time.sleep(0.005)
        delivered["after"] = list(host.window.scripts)

    host.on_start = lifecycle
    webui.run_gui("", "CONFIG", "RUTA")

    assert delivered["before"] == []
    assert len(delivered["after"]) == 1
    assert '"text": "uno"' in delivered["after"][0]


def test_close_event_delivers_the_rest_and_closes_the_window():
    actions = []
    window = SimpleNamespace(
        evaluate_js=lambda script: actions.append(script),
        destroy=lambda: actions.append("destroy"),
    )

    webui._deliver_to(window, [{"type": "log"}, {"type": "close"}])

    assert actions == ['window.joseante.apply([{"type": "log"}])', "destroy"]


def test_pump_can_be_stopped_from_its_own_delivery():
    stopped = threading.Event()
    pump = webui.EventPump(lambda _events: (pump.stop(), stopped.set()), 0.005)
    pump.start()
    pump.emit({"type": "close"})

    assert stopped.wait(WAIT_SECONDS)


def test_the_real_controller_has_every_method_the_window_calls():
    from joseante.controller import Controller

    for name in ("enqueue_url", "on_player_state", "close", "ready", "submit", "answer", "play", "log_tools", "activate_bookmark", "show_welcome"):
        assert callable(getattr(Controller, name))


def test_closing_the_window_closes_the_controller(host):
    webui.run_gui("", "CONFIG", "RUTA")

    assert StubController.last.closed.is_set()


def test_player_state_reaches_the_controller(host):
    webui.run_gui("", "CONFIG", "RUTA")

    StubController.last.args.player._on_state("1:original", "playing", "")

    assert StubController.last.player_states == [("1:original", "playing", "")]


@pytest.mark.parametrize(
    "screen, expected",
    [
        ((5120, 1369), (1616, 1219)),
        ((1920, 1017), (1616, 1017)),
        ((1024, 700), (1056, 883)),
    ],
)
def test_opening_size_fits_the_screen_without_going_below_the_minimum(monkeypatch, screen, expected):
    answers = {webui.SM_CXFULLSCREEN: screen[0], webui.SM_CYFULLSCREEN: screen[1]}
    fake_user32 = SimpleNamespace(GetSystemMetrics=answers.__getitem__)
    monkeypatch.setattr(webui.ctypes, "windll", SimpleNamespace(user32=fake_user32))

    assert webui._opening_size() == expected
