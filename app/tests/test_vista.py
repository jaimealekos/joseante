"""Pruebas de la vista (assets/ui) en Edge sin ventana, con un `Api` falso y sin red.

Cada escena de la vista se reproduce aquí solo con eventos de Python.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from joseante import about
from joseante.config import Config
from joseante.controller import Controller

playwright_api = pytest.importorskip("playwright.sync_api")

REPO = Path(__file__).resolve().parent.parent
INDEX_URL = (REPO / "assets" / "ui" / "index.html").as_uri()
VIEWPORT = {"width": 1085, "height": 940}
SUMMARY_WAIT_MS = 600  # la vista repinta el resumen como mucho cada 500 ms
MB = 1_000_000
WAIT_LIMIT = 180

# Api falso: guarda cada llamada; `window.__returns` fija lo que devuelve un método.
FAKE_API = """
window.__calls = [];
window.__returns = {};
window.__snapshot = %s;
window.pywebview = { api: new Proxy({}, { get: (_, name) => (...args) => {
  window.__calls.push([name, ...args]);
  if (name === "ready") return Promise.resolve(window.__snapshot);
  return Promise.resolve(window.__returns[name] ?? {});
} }) };
"""

SOURCE_ORDER = ("soulseek", "ytmusic", "youtube", "soundcloud", "bandcamp")
SOURCE_LABELS = {"soulseek": "Soulseek", "ytmusic": "YouTube Music", "youtube": "YouTube", "soundcloud": "SoundCloud", "bandcamp": "Bandcamp"}


class IdlePlayer:
    current = ""

    def available(self):
        return True

    def stop(self):
        self.current = ""


def real_snapshot():
    """`ready()` del controller de verdad: la vista se prueba con su forma exacta."""
    config = Config(
        output_dir=Path("D:/Música/joseante"), play_sound_when_done=True,
        source_order=SOURCE_ORDER, source_off=("soundcloud",),
        soulseek_user="discos_rip", soulseek_password="contraseña-falsa",
        tab="video", video_quality="max", subtitles=False, audio_format="mp3", mp3_bitrate="max",
        first_run_done=True,
    )
    taskbar = SimpleNamespace(set_state=lambda _s: None, set_paused=lambda: None, set_value=lambda _f: None)
    native = SimpleNamespace(folder=lambda: None, image=lambda: None, clipboard_get=lambda: "", clipboard_set=lambda _t: None)
    return Controller(config, Path("no-se-escribe.ini"), lambda _event: None, native, taskbar, IdlePlayer()).ready()


TRACKS = [
    ("Drempels", 13.3), ("Mr. Tiddles", 46.6), ("Magnetic North", 50.4), ("Cloud Cuckoo", 80.3),
    ("Immortal", 46.7), ("Fundamental", 87.7), ("Boileroom", 67.2), ("Bloodlock", 75.1),
    ("Requiem", 58.4), ("Golden Arm", 54.6), ("Wavy Gravy", 71.3),
]


def track(index, phase="pendiente", **fields):
    """`TrackUpdate` como lo emite el controller, con el tamaño de la maqueta."""
    title, size_mb = TRACKS[index % len(TRACKS)]  # las pruebas de maquetación piden más filas que pistas
    size = fields.pop("size_mb", size_mb) * MB
    update = dict(
        type="track", index=index, number=index + 1, title=title, artist="Sasha",
        phase=phase, source="", user="", ext="", bitrate=0, fraction=0.0, bytes=0, total=0,
        speed=0.0, place=-1, waited=0.0, wait_limit=0.0, attempt=1, attempts=1, error="",
    )
    update.update(fields)
    if phase == "bajando":
        update["total"] = int(size)
        update["bytes"] = int(size * update["fraction"])
    return update


def done_track(index, user="flacwarrior", ext=".flac", source="soulseek", size_mb=None, bitrate=0):
    """Una pista lista, precedida del `track` que trae su tamaño: lista ya no trae `total`."""
    size = dict(size_mb=size_mb) if size_mb else {}
    return [
        track(index, "bajando", source=source, user=user, ext=ext, fraction=0.5, speed=MB, **size),
        track(index, "lista", source=source, user=user, ext=ext, bitrate=bitrate, fraction=1.0),
    ]


def slsk(index, phase, user, **fields):
    return track(index, phase, source="soulseek", user=user, ext=".flac", **fields)


def waiting(index, phase, user, waited, **fields):
    return slsk(index, phase, user, waited=waited, wait_limit=WAIT_LIMIT, **fields)


def source(name, state, pending=0, found=0, reason=""):
    return dict(type="source", source=name, state=state, pending=pending, found=found, reason=reason)


def log(time, where, level, text, repeat=1):
    return dict(type="log", time=time, source=where, level=level, text=text, repeat=repeat)


def state(name="idle", tab="video", queue=(), elapsed=0.0):
    return dict(type="state", state=name, tab=tab, queue=list(queue), elapsed=elapsed)


def job(title="Sasha — Airdrawndagger (2002)", total=11):
    return dict(type="job", kind="music", title=title, total=total, mp3=False)


def video_job():
    return dict(type="job", kind="video", total=1, mp3=False, title="Sasha - Airdrawndagger (Full Album)")


def progress(stage, label, fraction=0.0, speed=0.0, eta=None, bytes_done=0):
    return dict(type="progress", stage=stage, label=label, fraction=fraction, speed=speed, eta=eta, bytes_done=bytes_done, message="")


def sources_event(off=("soundcloud",), notice="Con una sola marcada, se baja solo de ahí.", warn=False, account=""):
    rows, position = [], 0
    marked = len(SOURCE_ORDER) - len(off)
    for name in SOURCE_ORDER:
        enabled = name not in off
        position += enabled
        rows.append(dict(source=name, label=SOURCE_LABELS[name], enabled=enabled, position=position if enabled else None, locked=enabled and marked == 1))
    return dict(type="sources", rows=rows, notice=notice, notice_warn=warn, account_warning=account)


def summary(title, done, total, failed, fmt, elapsed, folder):
    text = f"incompleto, faltan {len(failed)}" if failed else "terminado"
    return dict(type="summary", kind="music", title=title, done=done, total=total, failed=failed, format=fmt, folder=folder, elapsed=elapsed, text=text)


QUEUE_YT = {"service": "youtube", "label": "YouTube", "url": "https://www.youtube.com/watch?v=hT_nvWreIhg"}
QUEUE_BC = {"service": "bandcamp", "label": "Bandcamp", "url": "https://floatingpoints.bandcamp.com/album/crush"}
QUEUE_SP = {"service": "spotify", "label": "Spotify", "url": "https://open.spotify.com/album/5ll74bqtkcXlKE7wwkMq4g"}

LADDER_LIVE = [
    source("soulseek", "terminada", 3, 8), source("ytmusic", "terminada", 2, 1),
    source("youtube", "terminada", 2, 0), source("bandcamp", "terminada", 2, 0),
]


def live_events():
    head = [job(), *LADDER_LIVE, *done_track(0), *done_track(1)]
    rows = [
        track(2, "bajando", source="soulseek", user="flacwarrior", ext=".flac", fraction=0.5, speed=MB),
        slsk(2, "etiquetando", "flacwarrior", fraction=1.0),
        slsk(3, "bajando", "flacwarrior", fraction=0.71, speed=2.3 * MB),
        slsk(4, "bajando", "mtm_archive", fraction=0.28, speed=2.4 * MB),
        waiting(5, "conectando", "vinylrip88", 14, attempt=2, attempts=3),
        waiting(6, "en-cola", "lossless_fan", 80, place=12, attempts=3),
        slsk(7, "encontrada", "mtm_archive", attempts=4),
        slsk(8, "fallida", "mtm_archive", error="mtm_archive rechazó el fichero: Too many files"),
        track(9, "dudosa", source="ytmusic", error="solo hay candidatos dudosos"),
        track(10, "dudosa", error="no se encontró en ninguna fuente"),
    ]
    logs = [
        log("17:38:03", "spotify", "info", "Sasha — Airdrawndagger (2002), 11 pistas."),
        log("17:38:09", "soulseek", "ok", "Conectado como discos_rip."),
        log("17:39:26", "soulseek", "info", "Termina con 8 de 11 seguras. Las otras 3 pasan a YouTube Music."),
        log("17:40:31", "soulseek", "error", "Requiem: mtm_archive rechazó el fichero: Too many files. Sin más candidatos."),
        log("17:43:05", "soulseek", "warn", "Fundamental: discos_lola no envió datos en 180 s. Candidato 2 de 3: vinylrip88."),
    ]
    running = state("running", "audio", [QUEUE_YT, QUEUE_BC], 316)
    blocked = soulseek_test("idle", "Sin probar", enabled=False)
    return [*head, *rows, *logs, blocked, running, progress("download", "bajando de Soulseek", 0.25, 4.7 * MB, None, int(109.4 * MB))]


def search_events():
    rows = [slsk(i, "encontrada", "flacwarrior", attempts=4) for i in range(5)]
    rows += [track(i, "buscando", source="soulseek") for i in range(5, 8)]
    rows += [track(i, "pendiente") for i in range(8, 11)]
    logs = [
        log("17:38:03", "spotify", "info", "Sasha — Airdrawndagger (2002), 11 pistas."),
        log("17:39:33", "soulseek", "warn", "Límite del servidor: 34 búsquedas cada 220 s. Las siguientes esperan su turno."),
    ]
    return [
        job(), source("soulseek", "probando", 6, 5), *rows, *logs,
        state("running", "audio", [], 91),
        progress("search", "buscando en Soulseek"),
    ]


def all_queued_events():
    rows = [
        waiting(0, "en-cola", "lossless_fan", 112, place=34, attempt=2, attempts=3),
        waiting(1, "en-cola", "lossless_fan", 112, place=35, attempt=2, attempts=3),
        waiting(2, "en-cola", "lossless_fan", 112, place=36, attempt=2, attempts=2),
        waiting(3, "en-cola", "vinylrip88", 41, attempt=2, attempts=2),
    ]
    rows += [slsk(i, "encontrada", "lossless_fan", attempts=2) for i in range(4, 11)]
    logs = [log("17:41:18", "soulseek", "info", "Drempels, Mr. Tiddles y Magnetic North: en la cola de lossless_fan, puestos 34 a 36.", 3)]
    return [
        job(), source("soulseek", "terminada", 0, 11), *rows, *logs,
        state("running", "audio", [], 306),
        progress("download", "en cola de otros usuarios"),
    ]


def other_sources_events():
    rows = []
    for i in range(7):
        rows += done_track(i, ["flacwarrior", "mtm_archive", "vinylrip88"][i % 3])
    rows += done_track(7, user="", ext=".mp3", source="ytmusic", size_mb=18.1, bitrate=320)
    rows += [
        track(8, "convirtiendo", source="ytmusic", ext=".mp3", bitrate=320, fraction=0.64),
        track(9, "encontrada", source="youtube"),
        track(10, "dudosa", error="no se encontró en ninguna fuente"),
    ]
    ladder = [
        source("soulseek", "terminada", 4, 7), source("ytmusic", "terminada", 2, 2),
        source("youtube", "terminada", 1, 1), source("bandcamp", "terminada", 1, 0),
    ]
    logs = [log("17:44:58", "yt music", "ok", "Bloodlock: MP3 320 kbps, 18,1 MB.")]
    return [
        job(), *ladder, *rows, *logs, state("running", "audio", [], 423),
        progress("convert", "convirtiendo a MP3"),
    ]


def final_ok_events():
    rows = []
    for i in range(11):
        rows += done_track(i, ["flacwarrior", "mtm_archive", "vinylrip88"][i % 3])
    final = summary("Sasha — Airdrawndagger (2002)", 11, 11, [], "11 FLAC, 651,6 MB · sin recodificar", 402, "D:\\Música\\joseante\\Sasha - 2002 - Airdrawndagger [FLAC]")
    logs = [log("17:44:44", "joseante", "ok", "11 pistas guardadas en D:\\Música\\joseante\\Sasha - 2002 - Airdrawndagger [FLAC].")]
    return [job(), *rows, *logs, state("finished", "audio", [], 402), final]


def final_failed_events():
    rows = []
    for i in range(11):
        if i == 7:
            rows.append(slsk(i, "fallida", "mtm_archive", error="mtm_archive no envió datos en 180 s"))
        elif i == 9:
            rows.append(track(i, "saltada"))
        elif i == 10:
            rows.append(track(i, "fallida", source="youtube", error="HTTP Error 403: Forbidden"))
        elif i == 8:
            rows += done_track(i, user="", ext=".mp3", source="ytmusic", size_mb=14.1, bitrate=320)
        else:
            rows += done_track(i, "mtm_archive" if i % 2 else "flacwarrior")
    failed = [
        dict(number=8, title="Bloodlock", phase="fallida", source="soulseek", reason="mtm_archive no envió datos en 180 s"),
        dict(number=10, title="Golden Arm", phase="saltada", source="", reason="la saltaste en la revisión"),
        dict(number=11, title="Wavy Gravy", phase="fallida", source="youtube", reason="HTTP Error 403: Forbidden"),
    ]
    final = summary("Sasha — Airdrawndagger (2002)", 8, 11, failed, "7 FLAC, 1 MP3, 406,3 MB · sin [FLAC] en la carpeta: no todas lo son", 522, "D:\\Música\\joseante\\Sasha - 2002 - Airdrawndagger")
    logs = [log("17:46:44", "joseante", "warn", "8 pistas guardadas en D:\\Música\\joseante\\Sasha - 2002 - Airdrawndagger. Faltan 3.")]
    return [job(), *rows, *logs, state("finished", "audio", [], 522), final]


def video_events(converting):
    logs = [log("18:02:11", "joseante", "info", "Iniciando descarga: https://www.youtube.com/watch?v=hT_nvWreIhg")]
    download = progress("download", "bajando vídeo", 0.62, 31.2 * MB, 17, 880 * MB)
    events = [video_job(), *logs, state("running", "video", [QUEUE_SP], 31), download]
    if converting:
        events += [
            state("running", "video", [QUEUE_SP], 80),
            progress("convert", "convirtiendo a H.264", 0.46, 6.4, 70),
            state("running", "video", [QUEUE_SP], 112),
        ]
    return events


COVER = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='200' height='200'%3E%3Crect width='200' height='200' fill='%23884455'/%3E%3C/svg%3E"

def artist_option(name, count):
    word = "pista" if count == 1 else "pistas"
    return {"name": name, "count": count, "label": f"{name}  ({count} {word})"}


CANDIDATES = [artist_option("Sasha", 9), artist_option("SASHA", 1), artist_option("Alexander Coe", 1)]
ALBUM_DATA = {
    "cover": COVER, "footer": "Spotify · 11 pistas", "artist": "Sasha", "album": "Airdrawndagger", "year": "2002",
    "candidates": CANDIDATES, "warning": "Las pistas tienen artistas distintos;\nse usará este en todas.",
    "folder": "Sasha - 2002 - Airdrawndagger",
}
PLAYLIST_DATA = {
    "cover": COVER, "name": "Lo mejor del verano", "year": "2026", "artist": "Various Artists",
    "folder": "Various Artists - 2026 - Lo mejor del verano", "choose_label": "Elegir imagen…",
    "name_hint": "Va en la carpeta y en la etiqueta Álbum.", "flac_note": "Se añade [FLAC] si todas las pistas son FLAC.",
    "info": "100 pistas. Cada pista conserva su artista en la etiqueta Artista;\nse numeran por el orden de la playlist.",
    "warning": "Spotify solo dio 100 de las 342 pistas de la playlist; se bajarán esas 100.",
}


def review_item(index, title, duration, reason, matches, selected=0, skip=False, has_preview=True, message=""):
    return {
        "index": index, "total": 11, "title": title, "artist": "Sasha", "duration": duration,
        "reason": reason, "reason_label": reason, "selected": selected, "skip": skip,
        "original_label": "▶ Original" if has_preview else "Sin muestra", "original_enabled": has_preview,
        "listen_label": "▶ Escuchar", "matches": matches, "message": message,
        "link_hint": ("Pega otro enlace" if matches else "Pega un enlace") + " (YouTube, SoundCloud, Bandcamp…)",
    }


def web_match(label):
    return {"label": label, "listenable": True, "listen_label": "▶ Escuchar", "note": ""}


def slsk_match(label):
    return {"label": label, "listenable": False, "listen_label": "▶ Escuchar", "note": ""}


REVIEW_DATA = {
    "header": "4 pistas necesitan revisión",
    "explanation": "Escucha la original y la opción elegida; cambia de opción, pega otro enlace o salta la pista.",
    "skip_all_label": "Saltar todas",
    "items": [
        review_item(5, "Immortal", "4:55", "dudosa", [web_match("YouTube · Immortal — Sasha · 5:01 (+6 s)")], has_preview=False),
        review_item(8, "Bloodlock", "7:54", "no se pudo bajar", [slsk_match("Soulseek · FLAC · 7:55 (+1 s) · vinylrip88"), web_match("YouTube Music · Bloodlock — Sasha · 7:54 (+0 s)")], message="Último error: mtm_archive rechazó el fichero: Too many files"),
        review_item(10, "Golden Arm", "5:45", "dudosa", [web_match("YouTube Music · Golden Arm — Sasha · 5:53 (+8 s)"), web_match("YouTube · Golden Arm (Original Mix) — Sasha · 5:51 (+6 s)"), slsk_match("Soulseek · FLAC · 5:45 (+0 s) · paco_rips")]),
        review_item(11, "Wavy Gravy", "7:30", "no encontrada", [], selected=None, skip=True, message="Ninguna fuente la tiene: pega un enlace o déjala saltada."),
    ],
}
QUEUE_DATA = {
    "header": "3 pistas no bajarán de inmediato",
    "wait_value": "esperar", "wait_label": "Esperar en Soulseek",
    "alternative_value": "alternativa", "alternative_label": "Usar alternativa",
    "tracks": [
        {"number": 7, "title": "Boileroom", "user": "lossless_fan", "position": "puesto 12", "alternative": "YouTube Music · 7:04 (+0 s)"},
        {"number": 8, "title": "Bloodlock", "user": "lossless_fan", "position": "cola anunciada 34", "alternative": "YouTube Music · 7:55 (+1 s)"},
        {"number": 10, "title": "Golden Arm", "user": "vinylrip88", "position": "cola anunciada 7", "alternative": "YouTube · 5:45 (+0 s)"},
    ],
}
ARTIST_DATA = {
    "intro": "Las pistas de este álbum tienen artistas distintos.\nElige el que se usará en la carpeta y en todas las pistas.",
    "help": "Cancelar detiene el trabajo y no guarda ninguna pista.",
    "candidates": CANDIDATES,
}
WELCOME_DATA = {
    "output_dir": "D:/Música/joseante",
    "tools": {"state": "ready", "text": "✓ yt-dlp, ffmpeg y deno listos."},
    "encoder": "✓ NVIDIA NVENC",
    "bookmarklet": "javascript:(function(){alert('marcador');})();",
    "instructions": "Crea un marcador nuevo en la barra de marcadores y pega esto como dirección. Púlsalo en cualquier vídeo para mandarlo a joseante.",
    "session_note": "Para vídeos privados, con edad o de cuentas que exigen entrar.",
}


def dialog(kind, data, dialog_id=1):
    return dict(type="dialog", id=dialog_id, kind=kind, data=data)


def soulseek_test(name, message, enabled=True):
    return dict(type="soulseek_test", state=name, text=message, enabled=enabled)


def idle(tab, *extra):
    return [state("idle", tab), *extra]


def option(key, value):
    return dict(type="option", key=key, value=value)


def link(url, **fields):
    event = dict(type="link", url=url, site="", title="", count=0, is_list=False, list_kind="playlist", has_list_param=False, music=False, error="")
    event.update(fields)
    return event


# Escena del prototipo -> eventos. youtube-error y atajos dependen de Api y teclado:
# los reproducen test_youtube_error_scene y test_atajos_scene.
SCENES = {
    "youtube-video": idle("video"),
    "youtube-audio": idle("audio"),
    "spotify-reposo": idle("audio", option("url", "https://open.spotify.com/album/2bFh3Nz8iFVb9d6Ys8NHLL")),
    "spotify-probando": idle("audio", soulseek_test("busy", "Probando…", enabled=False)),
    "spotify-conectado": idle("audio", soulseek_test("ok", "✓ Conectado como discos_rip.")),
    "spotify-error": idle("audio", soulseek_test("error", "✗ Error: usuario o contraseña incorrectos.")),
    "spotify-sin-cuenta": idle(
        "audio", option("soulseek_user", ""), option("soulseek_password", ""), soulseek_test("idle", "Sin probar", enabled=False),
        sources_event(("ytmusic", "youtube", "soundcloud", "bandcamp"), "! Es la única marcada: no se puede desmarcar.", True, "! Soulseek marcado sin cuenta: se saltará."),
    ),
    "bandcamp-reposo": idle("audio", option("url", "https://floatingpoints.bandcamp.com/album/crush")),
    "album-busqueda": search_events(),
    "album-en-vivo": live_events(),
    "album-todo-en-cola": all_queued_events(),
    "album-otras-fuentes": other_sources_events(),
    "video-bajando": video_events(False),
    "video-convirtiendo": video_events(True),
    "final-ok": final_ok_events(),
    "final-fallos": final_failed_events(),
    "dialogo-album": idle("audio", dialog("album", ALBUM_DATA)),
    "dialogo-playlist": idle("audio", dialog("playlist", PLAYLIST_DATA)),
    "dialogo-revisar": idle("audio", dialog("review", REVIEW_DATA)),
    "dialogo-cola": idle("audio", dialog("queue", QUEUE_DATA)),
    "dialogo-artista": idle("audio", dialog("artist", ARTIST_DATA)),
    "bienvenida": idle("video", dialog("welcome", WELCOME_DATA)),
    "foco-enlace": idle("video"),
    "foco-boton": idle("audio"),
}


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as driver:
        engine = driver.chromium.launch(channel="msedge", headless=True)
        yield engine
        engine.close()


@pytest.fixture
def open_view(browser):
    """Abre la vista; al acabar comprueba que la consola no ha dado ningún error."""
    contexts = []
    problems = []

    def opener(snapshot=None, viewport=VIEWPORT):
        context = browser.new_context(viewport=viewport)
        page = context.new_page()
        contexts.append(context)
        page.on("console", lambda m: problems.append(m.text) if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.on("requestfailed", lambda r: problems.append(f"falló {r.url}"))
        page.route("http*://**", lambda route: (problems.append(f"red: {route.request.url}"), route.abort()))
        page.add_init_script(FAKE_API % json.dumps({**real_snapshot(), **(snapshot or {})}))
        page.goto(INDEX_URL)
        page.wait_for_function("window.__calls.length > 0 && document.body.dataset.job !== undefined")
        page.evaluate("document.fonts.ready.then(() => true)")
        return page

    yield opener
    for context in contexts:
        context.close()
    assert problems == []


def apply(page, events):
    page.evaluate("(events) => window.joseante.apply(events)", events)


def settle(page):
    """Espera dos fotogramas: la vista recoloca paneles con ResizeObserver, que avisa
    tras maquetar y antes de pintar. Medir sin esperar ve el tamaño anterior."""
    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")


def calls(page, name=None):
    recorded = page.evaluate("window.__calls")
    return [c[1:] for c in recorded if c[0] == name] if name else recorded


def text(page, selector):
    return page.locator(selector).inner_text()


def line_px(page):
    return page.evaluate("parseFloat(getComputedStyle(document.querySelector('#log')).lineHeight)")


def log_lines(page):
    return page.evaluate("document.querySelector('#log-scroll').clientHeight") / line_px(page)


def log_at_end(page):
    return page.evaluate("""() => {
        const s = document.querySelector('#log-scroll');
        return s.scrollTop + s.clientHeight >= s.scrollHeight - parseFloat(getComputedStyle(document.querySelector('#log')).lineHeight);
    }""")


def last_log_visible(page):
    return page.evaluate("""() => {
        const scroller = document.querySelector('#log-scroll');
        const last = document.querySelector('#log li:last-child');
        if (!last) return false;
        const s = scroller.getBoundingClientRect();
        const l = last.getBoundingClientRect();
        return l.top >= s.top - 1 && l.bottom <= s.bottom + 1 && s.bottom <= innerHeight;
    }""")


def start_music_job(page, rows=16):
    apply(page, [state("running", "audio", [], 2), job(total=rows)])
    apply(page, [track(i, "lista", source="youtube", ext=".mp3", bitrate=320, fraction=1.0) for i in range(rows)])


def drag_split(page, dy):
    box = page.locator("#split").bounding_box()
    x = box["x"] + box["width"] / 2
    y = box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y + dy, steps=5)
    page.mouse.up()


def show_scene(page, name):
    apply(page, SCENES[name])
    settle(page)
    if name.startswith(("album", "final", "video")):
        page.wait_for_timeout(SUMMARY_WAIT_MS)


# --- Escenas ----------------------------------------------------------------


def test_cancel_keeps_its_whole_visible_row_under_the_options_button(open_view):
    page = open_view()
    show_scene(page, "album-en-vivo")

    hit = page.evaluate("""() => {
      const r = document.querySelector('#btn-cancel').getBoundingClientRect();
      return document.elementFromPoint(r.x + r.width / 2, r.y + 13).id;
    }""")

    assert hit == "btn-cancel"


@pytest.mark.parametrize("name", SCENES)
def test_each_visible_button_receives_its_own_click(open_view, name):
    """.btn mide 44 px en una fila de 20: uno apilado no debe tapar al de arriba."""
    page = open_view()
    show_scene(page, name)

    stolen = page.evaluate("""() => {
      const scope = document.querySelector('dialog[open]') ?? document;
      return [...scope.querySelectorAll('button')].filter((b) => b.offsetParent).filter((b) => {
        const r = b.getBoundingClientRect();
        const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
        return hit && !b.contains(hit) && hit.matches('button');
      }).map((b) => b.textContent);
    }""")

    assert stolen == []


@pytest.mark.parametrize("name", SCENES)
def test_every_scene_paints_from_events_without_console_errors(open_view, name):
    show_scene(open_view(), name)


def test_scene_list_covers_the_prototype():
    path = REPO / "assets" / "ui" / "prototipo.js"
    if not path.is_file():
        pytest.skip("el prototipo de diseño solo está en el repositorio de desarrollo")
    prototype = path.read_text(encoding="utf-8")
    for name in [*SCENES, "youtube-error", "atajos"]:
        if name == "bienvenida":  # pantalla posterior al prototipo
            continue
        assert f'"{name}"' in prototype or f"{name}:" in prototype


def test_youtube_error_scene(open_view):
    page = open_view()
    page.fill("#url", "www.youtube")
    page.click("#btn-go")
    apply(page, [dict(type="field_error", field="url", text="El enlace no parece válido; revísalo.")])

    assert calls(page, "set_url") == [["www.youtube"]]
    assert calls(page, "submit") == [["www.youtube", ""]]
    assert text(page, "#url-error") == "✗ El enlace no parece válido; revísalo."
    assert page.get_attribute("#url", "aria-invalid") == "true"

    apply(page, [dict(type="field_error", field="url", text="")])
    assert page.is_hidden("#url-error-row")


def test_output_dir_error_marks_its_field(open_view):
    page = open_view()
    apply(page, [dict(type="field_error", field="output_dir", text="Falta la carpeta.")])

    assert page.get_attribute("#folder", "aria-invalid") == "true"
    assert page.is_hidden("#url-error-row")


def test_bienvenida_scene(open_view):
    page = open_view()
    show_scene(page, "bienvenida")

    assert page.locator("dialog[open]").evaluate_all("(n) => n.map((d) => d.id)") == ["dlg-welcome"]
    assert page.input_value("#welcome-folder") == "D:/Música/joseante"
    assert "NVIDIA" in text(page, "#welcome-encoder")
    assert page.input_value("#welcome-code").startswith("javascript:")
    assert "listos" in text(page, "#welcome-tools")

    apply(page, [dict(type="tools", state="error", text="✗ no se pudo instalar ffmpeg")])

    assert "no se pudo instalar" in text(page, "#welcome-tools")
    assert page.get_attribute("#welcome-tools", "data-state") == "error"


def test_atajos_scene(open_view):
    page = open_view()
    page.keyboard.press("F1")

    assert page.locator("dialog[open]").evaluate_all("(n) => n.map((d) => d.id)") == ["dlg-keys"]
    assert "ctrl+1 2" in text(page, "#keytable")


def test_ready_is_called_once_at_start(open_view):
    assert calls(open_view(), "ready") == [[]]


def test_snapshot_fills_options_and_controls(open_view):
    page = open_view()

    assert "joseante" in page.input_value("#folder")
    assert page.input_value("#video-quality") == "max"
    assert not page.is_checked("#subtitles")
    assert page.input_value("#subtitle-langs") == "es,en"
    assert page.is_checked("#done-sound")
    assert not page.is_checked("#done-close")
    assert page.input_value("#sl-user") == "discos_rip"
    assert page.input_value("#sl-quality") == "flacPreferido"
    assert text(page, "#log").endswith("Pega un enlace y pulsa Descargar.")


def test_snapshot_with_a_job_running_restores_rows_and_log(open_view):
    page = open_view(snapshot={
        "state": {**state("running", "audio", elapsed=10)},
        "job": {"kind": "music", "title": "Álbum", "total": 2, "mp3": False},
        "tracks": [slsk(0, "bajando", "ana", fraction=0.5, speed=MB), track(1)],
        "log": [log("10:00:00", "joseante", "info", "Empieza.")],
    })

    assert page.is_visible("#p-transfers")
    assert page.locator("#transfers tr").count() == 2
    assert text(page, "#log").count("Empieza.") == 1
    assert "Pega un enlace" not in text(page, "#log")
    assert text(page, "#st-time") == "0:10"


def test_snapshot_restores_an_open_dialog(open_view):
    page = open_view(snapshot={"dialogs": [{"id": 3, "kind": "queue", "data": QUEUE_DATA}]})

    assert page.locator("dialog[open]").evaluate_all("(n) => n.map((d) => d.id)") == ["dlg-queue"]


def test_idle_shows_no_time_even_if_python_sends_zero(open_view):
    page = open_view()
    apply(page, [state("idle", "video", elapsed=0.0)])

    assert text(page, "#st-time") == "—"


def test_the_url_of_the_tab_comes_from_the_snapshot(open_view):
    urls = {"video": "https://y", "audio": ""}

    assert open_view(snapshot={"urls": urls}).input_value("#url") == "https://y"


def test_log_keeps_only_the_limit_of_python(open_view):
    page = open_view(snapshot={"log_limit": 3})
    apply(page, [log("10:00:00", "j", "info", f"Línea {n}.") for n in range(5)])

    assert page.locator("#log li .log__text").all_inner_texts() == ["Línea 2.", "Línea 3.", "Línea 4."]


def test_an_error_python_also_logs_is_shown_once(open_view):
    page = open_view()
    page.evaluate("window.__returns.paste = {error: 'Portapapeles vacío.'}")
    page.click("#btn-paste")
    page.wait_for_function("document.querySelector('#log').innerText.includes('Portapapeles vacío.')")
    apply(page, [{**log("10:00:00", "joseante", "warn", "Portapapeles vacío."), "id": 9}])

    assert text(page, "#log").count("Portapapeles vacío.") == 1


def test_live_scene_paints_rows_and_summary(open_view):
    page = open_view()
    show_scene(page, "album-en-vivo")

    assert text(page, "#st-state") == "en curso · bajando de Soulseek"
    assert text(page, "#st-queue") == "2 enlaces"
    assert text(page, "#st-time") == "5:16"
    assert page.locator("#transfers tr").count() == 11
    assert page.locator("#sum-map i").count() == 11
    assert text(page, "#sum-done") == "2"
    assert text(page, "#sum-active") == "4"
    assert text(page, "#sum-queued") == "1"
    assert text(page, "#sum-review") == "2"
    assert text(page, "#sum-failed") == "1"
    assert text(page, "#sum-left") + text(page, "#sum-why") == "no se sabe, hay pistas en cola"
    assert text(page, "#btn-go") == "Añadir a la cola"
    assert page.is_enabled("#btn-cancel")
    assert page.is_disabled("#btn-test")
    assert "añadir a la cola" in text(page, "#keys")
    assert page.is_hidden("#src-options")


@pytest.mark.parametrize(
    ("phase_fields", "detail", "glyph_class"),
    [
        (dict(phase="pendiente"), "espera su búsqueda", "state__glyph"),
        (dict(phase="buscando", source="soulseek"), "sin coincidencia segura todavía", "state__glyph spin"),
        (dict(phase="encontrada", source="soulseek", user="ana", ext=".flac", attempts=4), "FLAC · ana · candidato 1 de 4 · espera plaza", "state__glyph"),
        (dict(phase="encontrada", source="youtube"), "coincidencia segura · espera su turno", "state__glyph"),
        (dict(phase="conectando", source="soulseek", user="ana", waited=14, wait_limit=180, attempt=2, attempts=3), "ana · candidato 2/3 · sin respuesta · 0:14 de 3:00", "state__glyph spin"),
        (dict(phase="en-cola", source="soulseek", user="ana", waited=80, wait_limit=180, place=12, attempts=3), "ana · puesto 12 · 1:20 de 3:00, luego otro usuario", "state__glyph"),
        (dict(phase="en-cola", source="soulseek", user="ana", waited=80, wait_limit=180, place=-1), "único candidato · esperando turno · sin puesto · 1:20 de 3:00", "state__glyph"),
        (dict(phase="convirtiendo", ext=".mp3", bitrate=320), "ffmpeg a MP3 320 kbps", "state__glyph spin"),
        (dict(phase="etiquetando", source="soulseek"), "etiquetas y portada, sin recodificar", "state__glyph spin"),
        (dict(phase="fallida", error="HTTP Error 403: Forbidden"), "HTTP Error 403: Forbidden", "state__glyph"),
        (dict(phase="dudosa", error="solo hay dudosos"), "solo hay dudosos · se revisa al final", "state__glyph"),
        (dict(phase="saltada"), "la saltaste en la revisión", "state__glyph"),
    ],
)
def test_row_detail_says_what_the_design_table_says(open_view, phase_fields, detail, glyph_class):
    page = open_view()
    fields = dict(phase_fields)
    phase = fields.pop("phase")
    apply(page, [job(total=1), track(0, phase, **fields)])

    assert text(page, "#transfers .detail") == detail
    assert page.get_attribute("#transfers .state__glyph", "class") == glyph_class


def test_web_source_is_a_link_and_soulseek_stays_plain_text(open_view):
    page = open_view()
    apply(page, [
        job(total=3),
        track(0, "encontrada", source="youtube", url="https://www.youtube.com/watch?v=abc"),
        track(1, "encontrada", source="soulseek", url="slsk://par/uno"),
        track(2, "encontrada", source="youtube", url="javascript:alert(1)"),
    ])

    rows = page.locator("#transfers tr")
    link = rows.nth(0).locator("a.src-link")
    assert link.count() == 1
    assert link.inner_text() == "YouTube"
    assert link.get_attribute("href") == "https://www.youtube.com/watch?v=abc"
    assert link.get_attribute("title") == "https://www.youtube.com/watch?v=abc"
    assert rows.nth(1).locator("a").count() == 0
    assert "Soulseek" in rows.nth(1).inner_text()
    assert rows.nth(2).locator("a").count() == 0
    assert rows.nth(2).locator("td").nth(2).inner_text() == "YouTube"


def test_source_link_underlines_only_on_hover(open_view):
    page = open_view()
    apply(page, [
        job(total=1),
        track(0, "encontrada", source="youtube", url="https://www.youtube.com/watch?v=abc"),
    ])
    link = page.locator("#transfers a.src-link")
    decoration = "el => getComputedStyle(el).textDecorationLine"

    assert link.evaluate(decoration) == "none"
    link.hover()
    assert link.evaluate(decoration) == "underline"


def test_source_link_click_opens_that_row(open_view):
    page = open_view()
    apply(page, [
        job(total=4),
        track(3, "encontrada", source="bandcamp", url="https://bc/3"),
    ])

    page.locator("#transfers a.src-link").click()

    assert calls(page, "open_source") == [[3]]


def test_source_link_opens_with_the_keyboard(open_view):
    page = open_view()
    apply(page, [
        job(total=1),
        track(0, "encontrada", source="soundcloud", url="https://sc/0"),
    ])

    page.locator("#transfers a.src-link").focus()
    page.keyboard.press("Enter")

    assert calls(page, "open_source") == [[0]]


def test_downloading_row_shows_bytes_left_and_speed_in_its_own_column(open_view):
    page = open_view()
    apply(page, [job(total=1), slsk(3, "bajando", "ana", fraction=0.5, speed=2 * MB, size_mb=20)])

    assert text(page, "#transfers .detail") == "10,0 de 20,0 MB · ana · queda 0:05"
    assert text(page, "#transfers td.speed") == "2,0 MB/s"
    assert page.get_attribute("#transfers .detail", "colspan") in (None, "1")


def test_other_phases_use_the_speed_column_for_text(open_view):
    page = open_view()
    apply(page, [job(total=1), track(0, "buscando")])

    assert page.get_attribute("#transfers .detail", "colspan") == "2"
    assert page.is_hidden("#transfers td.speed")


def test_downloading_without_speed_does_not_invent_time_left(open_view):
    page = open_view()
    apply(page, [job(total=1), slsk(0, "bajando", "ana", fraction=0.5, speed=0.0)])

    assert "queda" not in text(page, "#transfers .detail")


def test_done_row_remembers_the_last_total(open_view):
    page = open_view()
    apply(page, [job(total=1), *done_track(0, "ana", size_mb=23.4)])

    assert text(page, "#transfers .detail") == "FLAC · 23,4 MB · ana"


def test_done_row_without_known_total_does_not_invent_a_size(open_view):
    page = open_view()
    apply(page, [job(total=1), slsk(0, "lista", "ana", fraction=1.0)])

    assert text(page, "#transfers .detail") == "FLAC · ana"


def test_web_done_rows_show_format_and_bitrate_without_size(open_view):
    page = open_view()
    apply(page, [
        job(total=2),
        *done_track(0, user="", ext=".mp3", source="bandcamp", size_mb=3.2, bitrate=128),
        *done_track(1, user="", ext=".mp3", source="ytmusic", size_mb=7.4, bitrate=320),
    ])

    assert page.locator("#transfers .detail").all_inner_texts() == ["MP3 128", "MP3 320"]
    assert "MB" not in text(page, "#transfers")


@pytest.mark.parametrize(
    ("events", "left"),
    [
        ([track(0, "buscando"), slsk(1, "bajando", "a", fraction=0.5, speed=MB)], "no se sabe, aún se busca"),
        ([waiting(0, "en-cola", "a", 5), track(1, "encontrada")], "no se sabe, nadie envía aún"),
        ([waiting(0, "en-cola", "a", 5), slsk(1, "bajando", "a", fraction=0.5, speed=MB)], "no se sabe, hay pistas en cola"),
        ([track(0, "encontrada"), slsk(1, "bajando", "a", fraction=0.5, speed=MB)], "no se sabe, quedan pistas sin empezar"),
        ([slsk(0, "bajando", "a", fraction=0.5, speed=2 * MB, size_mb=20), slsk(1, "etiquetando", "a", fraction=1.0)], "0:05"),
    ],
)
def test_time_left_only_has_a_figure_when_it_is_known(open_view, events, left):
    page = open_view()
    apply(page, [job(total=2), *events])
    page.wait_for_timeout(SUMMARY_WAIT_MS)

    assert text(page, "#sum-left") + text(page, "#sum-why") == left


def test_source_ladder_follows_the_user_order_and_explains_each_source(open_view):
    page = open_view()
    apply(page, [job(), source("soulseek", "terminada", 3, 8), source("ytmusic", "probando", 2, 1), source("youtube", "desactivada", reason="cuenta rechazada")])
    page.wait_for_timeout(SUMMARY_WAIT_MS)

    steps = page.locator("#sum-ladder .ladder__step").all_inner_texts()
    assert steps == ["✓ Soulseek 8 de 11", "▸ YouTube Music 1 de 3, busca", "– YouTube cuenta rechazada", "· Bandcamp", "– SoundCloud desmarcada"]


def test_sources_not_needed_say_so(open_view):
    page = open_view()
    apply(page, [job(), source("soulseek", "terminada", 0, 11)])
    page.wait_for_timeout(SUMMARY_WAIT_MS)

    assert "– YouTube no hizo falta" in text(page, "#sum-ladder")


def test_speed_graph_is_scaled_to_the_window_with_a_floor(open_view):
    page = open_view()
    apply(page, [job(total=1), state("running", "audio")])
    page.evaluate("view.samples = [500000, 1000000, 2000000]")
    page.evaluate("paintSummary()")

    assert text(page, "#sum-spark")[-3:] == "▃▅█"
    assert len(text(page, "#sum-spark")) == 16


# --- Actualización por celda ------------------------------------------------


OBSERVE = """() => {
  window.__mutations = [];
  new MutationObserver((records) => {
    for (const r of records) window.__mutations.push(r.target.nodeType === 1 ? r.target : r.target.parentElement);
  }).observe(document.querySelector("#transfers-table"), {subtree: true, childList: true, attributes: true, characterData: true});
  window.__table = document.querySelector("#transfers-table");
  window.__body = document.querySelector("#transfers");
  window.__rows = [...document.querySelectorAll("#transfers tr")];
  window.__cells = window.__rows.map((tr) => [...tr.children]);
}"""


def test_a_track_update_touches_only_cells_of_its_row(open_view):
    page = open_view()
    apply(page, live_events())
    page.evaluate(OBSERVE)

    apply(page, [slsk(3, "bajando", "flacwarrior", fraction=0.8, speed=2.5 * MB)])
    page.wait_for_function("window.__mutations.length > 0")

    result = page.evaluate("""() => ({
      table: window.__table === document.querySelector("#transfers-table"),
      body: window.__body === document.querySelector("#transfers"),
      rows: window.__rows.every((tr, i) => tr === document.querySelectorAll("#transfers tr")[i]),
      cells: window.__cells.every((cells, i) => cells.every((td, j) => td === window.__rows[i].children[j])),
      outside: window.__mutations.filter((node) => node.closest("tr") !== window.__rows[3]).length,
      structural: window.__mutations.filter((node) => node.matches("tbody, table")).length,
    })""")
    assert result == {"table": True, "body": True, "rows": True, "cells": True, "outside": 0, "structural": 0}


def test_repeating_the_same_track_writes_nothing(open_view):
    page = open_view()
    apply(page, live_events())
    update = slsk(3, "bajando", "flacwarrior", fraction=0.71, speed=2.3 * MB)
    apply(page, [update])
    page.evaluate(OBSERVE)

    apply(page, [update])
    page.wait_for_timeout(50)

    assert page.evaluate("window.__mutations.length") == 0


def test_spinner_is_not_restarted_while_the_row_keeps_spinning(open_view):
    page = open_view()
    apply(page, [job(total=1), waiting(0, "conectando", "ana", 1)])
    page.evaluate("""() => {
      window.__glyph = document.querySelector('#transfers .state__glyph');
      window.__animation = window.__glyph.getAnimations({subtree: true})[0];
    }""")

    apply(page, [waiting(0, "conectando", "ana", 2), track(0, "convirtiendo", ext=".mp3")])

    assert page.evaluate("""() => window.__animation !== undefined
      && window.__animation.playState === 'running'
      && window.__glyph === document.querySelector('#transfers .state__glyph')
      && window.__glyph.getAnimations({subtree: true})[0] === window.__animation""")


def test_rows_arriving_out_of_order_are_placed_by_index(open_view):
    page = open_view()
    apply(page, [job(total=3), track(2), track(0), track(1)])

    assert page.locator("#transfers .num-cell").all_inner_texts() == ["01", "02", "03"]


def test_new_job_clears_the_previous_table(open_view):
    page = open_view()
    apply(page, final_failed_events())
    apply(page, [job("Otro", total=1), track(0), state("running", "audio")])

    assert page.locator("#transfers tr").count() == 1
    assert page.is_hidden("#p-result")
    assert page.is_visible("#summary")
    assert text(page, "#transfers-title") == "Otro"


def test_titles_are_escaped_and_never_interpreted(open_view):
    page = open_view()
    apply(page, [job("<b>x</b>", total=1), {**track(0, "fallida", error="<img src=x>"), "title": "<i>t</i>"}, log("1", "j", "warn", "<u>y</u>")])

    assert text(page, "#transfers-title") == "<b>x</b>"
    assert text(page, "#transfers .title") == "<i>t</i>"
    assert text(page, "#transfers .detail") == "<img src=x>"
    assert "<u>y</u>" in text(page, "#log")
    assert page.locator("#transfers img, #log u, #transfers-title b").count() == 0


# --- Bitácora, vídeo, resultado --------------------------------------------


def test_log_repeat_with_same_id_updates_the_line(open_view):
    page = open_view()
    apply(page, [{**log("10:00:00", "joseante", "warn", "Aviso."), "id": 7}])
    count = page.locator("#log li").count()
    apply(page, [{**log("10:00:01", "joseante", "warn", "Aviso.", repeat=2), "id": 7}])

    assert page.locator("#log li").count() == count
    assert text(page, "#log li:last-child .log__text") == "Aviso. ×2"
    assert text(page, "#log li:last-child .log__time") == "10:00:01"


@pytest.mark.parametrize(
    ("level", "css", "glyph"),
    [("info", "info", "·"), ("ok", "ok", "✓"), ("warn", "warn", "!"), ("error", "err", "✗")],
)
def test_log_levels_of_the_contract_paint_their_class_and_glyph(open_view, level, css, glyph):
    page = open_view()
    apply(page, [log("10:00:00", "joseante", level, "Texto.")])

    assert f"log__item--{css}" in page.get_attribute("#log li:last-child", "class")
    assert text(page, "#log li:last-child .log__glyph") == glyph


def test_idle_hint_is_the_line_python_gives_and_the_view_invents_none(open_view):
    assert open_view().locator("#log li .log__text").all_inner_texts() == ["Pega un enlace y pulsa Descargar."]
    assert open_view(snapshot={"log": []}).locator("#log li").count() == 0


def test_log_follows_the_end_unless_the_user_scrolled_up(open_view):
    page = open_view()
    apply(page, [log("10:00:00", "j", "info", f"Línea {n}.") for n in range(60)])
    at_end = "(() => { const s = document.querySelector('#log-scroll'); return s.scrollTop + s.clientHeight >= s.scrollHeight - 1; })()"
    assert page.evaluate(at_end)

    page.evaluate("document.querySelector('#log-scroll').scrollTop = 0")
    apply(page, [log("10:00:00", "j", "info", "Otra.")])

    assert page.evaluate("document.querySelector('#log-scroll').scrollTop") == 0


def test_log_follows_the_end_in_a_batch_with_the_table_visible_at_minimum_size(open_view):
    page = open_view(viewport={"width": 1040, "height": 844})
    start_music_job(page)
    apply(page, [log("10:00:00", "j", "info", f"Línea {n}.") for n in range(50)])

    assert last_log_visible(page)
    assert log_at_end(page)


def test_log_follows_the_end_line_by_line_with_the_table_visible(open_view):
    page = open_view(viewport={"width": 1040, "height": 844})
    start_music_job(page)
    for n in range(50):
        apply(page, [log("10:00:00", "j", "info", f"Línea {n}.")])

    assert last_log_visible(page)


def test_new_track_rows_do_not_break_the_follow_at_the_end(open_view):
    page = open_view(viewport={"width": 1040, "height": 844})
    start_music_job(page, rows=4)
    apply(page, [log("10:00:00", "j", "info", f"Línea {n}.") for n in range(50)])
    assert last_log_visible(page)

    apply(page, [track(10, "bajando", source="youtube", ext=".mp3", fraction=0.5, speed=MB, size_mb=10)])

    assert last_log_visible(page)


def test_scrolling_up_stops_the_follow_and_going_back_resumes_it(open_view):
    page = open_view(viewport={"width": 1040, "height": 844})
    start_music_job(page)
    apply(page, [log("10:00:00", "j", "info", f"Línea {n}.") for n in range(50)])
    page.evaluate("document.querySelector('#log-scroll').scrollTop = 0")
    apply(page, [log("10:00:00", "j", "info", "No me muevas.")])
    assert page.evaluate("document.querySelector('#log-scroll').scrollTop") == 0

    page.evaluate("const s = document.querySelector('#log-scroll'); s.scrollTop = s.scrollHeight")
    apply(page, [log("10:00:00", "j", "info", "Vuelvo al final.")])

    assert last_log_visible(page)
    assert log_at_end(page)


def test_log_keeps_following_after_a_window_resize(open_view):
    page = open_view()
    start_music_job(page)
    apply(page, [log("10:00:00", "j", "info", f"Línea {n}.") for n in range(50)])

    page.set_viewport_size({"width": 1040, "height": 844})

    settle(page)
    apply(page, [log("10:00:00", "j", "info", "Tras redimensionar.")])

    assert last_log_visible(page)


def test_video_shows_stage_and_truthful_progress(open_view):
    page = open_view()
    show_scene(page, "video-bajando")

    assert text(page, "#st-progress") == "1/2 · 62%"
    assert text(page, "#st-state") == "en curso · bajando vídeo"
    stage = page.locator("#video-stages .stage").nth(1).inner_text()
    assert "62%" in stage and "880 MB" in stage and "31,2 MB/s" in stage and "queda 0:17" in stage
    assert page.is_hidden("#p-transfers")


def test_video_convert_keeps_the_download_as_done_with_what_it_took(open_view):
    page = open_view()
    show_scene(page, "video-convirtiendo")

    assert text(page, "#st-progress") == "2/2 · 46%"
    first = page.locator("#video-stages .stage").nth(1).inner_text()
    second = page.locator("#video-stages .stage").nth(2).inner_text()
    assert "100%" in first and "lista" in first and "0:49" in first
    assert "46%" in second and "H.264" in second and "×6,4" in second and "queda 1:10" in second


def test_unknown_eta_is_never_a_number(open_view):
    page = open_view()
    apply(page, [video_job(), state("running", "video"), progress("download", "bajando vídeo", 0.1)])

    assert "queda" not in page.locator("#video-stages .stage").nth(1).inner_text()


def test_final_ok_shows_result_without_summary_or_speed_column(open_view):
    page = open_view()
    show_scene(page, "final-ok")

    assert text(page, "#st-state") == "terminado"
    assert text(page, "#st-progress") == "100%"
    assert page.get_attribute("#result svg", "aria-label") == "11 de 11"
    assert "✓ Terminado" in text(page, "#result")
    assert "11 FLAC" in text(page, "#result")
    assert page.is_hidden("#summary")
    assert page.is_visible("#p-transfers")
    assert "is-final" in page.get_attribute("#transfers-table", "class")
    assert text(page, "#btn-go") == "Descargar"
    assert page.is_disabled("#btn-cancel")
    assert "descargar otro" in text(page, "#keys")


def test_final_with_failures_lists_each_one_with_its_reason(open_view):
    page = open_view()
    show_scene(page, "final-fallos")

    assert text(page, "#st-state") == "incompleto, faltan 3"
    assert text(page, "#st-progress") == "73%"
    assert "! Faltan 3 pistas" in text(page, "#result")
    misses = page.locator(".miss:not(.miss--head)").all_inner_texts()
    assert len(misses) == 3
    assert "mtm_archive no envió datos en 180 s" in misses[0]
    assert "HTTP Error 403: Forbidden" in misses[2]
    assert "2 fallidas" in text(page, "#result")
    assert "1 saltada" in text(page, "#result")


def test_every_digit_can_be_drawn_in_the_result(open_view):
    page = open_view()
    apply(page, [job(total=1), summary("x", 0, 1234567890, [], "", 1, "")])

    assert page.get_attribute("#result svg", "aria-label") == "0 de 1234567890"


def test_open_folder_from_the_result(open_view):
    page = open_view()
    show_scene(page, "final-ok")
    page.click("#btn-open-result")

    assert calls(page, "open_folder") == [[]]


@pytest.mark.parametrize(
    ("name", "expected"), [("failed", "falló"), ("cancelled", "cancelado"), ("idle", "en reposo")]
)
def test_other_states_are_named_in_the_header(open_view, name, expected):
    page = open_view()
    apply(page, [state(name, "video")])

    assert text(page, "#st-state") == expected


# --- Controles --------------------------------------------------------------


def test_video_and_audio_tabs_show_their_own_options(open_view):
    page = open_view()
    assert page.is_visible("#panel-video")
    assert page.is_hidden("#panel-audio")

    page.click("#tab-audio")
    assert page.is_visible("#panel-audio")
    assert page.is_hidden("#panel-video")
    assert page.is_checked("#audio-mp3")
    assert page.is_enabled("#mp3-bitrate")

    page.check("#audio-original")
    assert calls(page, "set_option")[-1] == ["audio_format", "original"]


def test_each_option_is_saved_at_the_moment_it_changes(open_view):
    page = open_view()
    page.fill("#folder", "E:\\x")
    page.uncheck("#done-sound")
    page.check("#done-close")
    page.select_option("#video-quality", "1080")
    page.check("#subtitles")
    page.fill("#subtitle-langs", "es")
    page.fill("#trim-from", "1:20")
    page.fill("#trim-to", "3:45")
    page.click("#tab-audio")
    page.check("#audio-original")
    page.select_option("#mp3-bitrate", "192")
    page.fill("#sl-user", "u")
    page.fill("#sl-pass", "p")
    page.select_option("#sl-quality", "flac")

    saved = calls(page, "set_option")
    assert [c for i, c in enumerate(saved) if i == 0 or saved[i - 1] != c] == [
        ["output_dir", "E:\\x"],
        ["play_sound_when_done", False],
        ["close_when_done", True],
        ["video_quality", "1080"],
        ["subtitles", True],
        ["subtitle_langs", "es"],
        ["trim_from", "1:20"],
        ["trim_to", "3:45"],
        ["tab", "audio"],
        ["audio_format", "original"],
        ["mp3_bitrate", "192"],
        ["soulseek_user", "u"],
        ["soulseek_password", "p"],
        ["soulseek_quality", "flac"],
    ]


def test_option_from_python_updates_the_control_without_saving_again(open_view):
    page = open_view()
    apply(page, [option("output_dir", "F:\\otra"), option("close_when_done", True)])

    assert page.input_value("#folder") == "F:\\otra"
    assert page.is_checked("#done-close")
    assert calls(page, "set_option") == []


def test_subtitles_enable_their_language_field(open_view):
    page = open_view()
    assert page.is_disabled("#subtitle-langs")
    page.check("#subtitles")

    assert page.is_enabled("#subtitle-langs")


def test_text_options_are_saved_again_when_they_lose_focus(open_view):
    page = open_view()
    page.locator("#folder").focus()
    page.locator("#url").focus()

    assert calls(page, "set_option")[-1] == ["output_dir", page.input_value("#folder")]


def test_sources_reorder_and_toggle_call_set_sources(open_view):
    page = open_view()
    page.click("#tab-audio")

    page.click('[aria-label="Bajar Soulseek"]')
    page.locator('[data-source="bandcamp"] input').uncheck()

    assert calls(page, "set_sources") == [
        [["ytmusic", "soulseek", "youtube", "soundcloud", "bandcamp"], ["soundcloud"]],
        [list(SOURCE_ORDER), ["soundcloud", "bandcamp"]],
    ]


def test_sources_show_what_python_says(open_view):
    page = open_view()
    page.click("#tab-audio")
    apply(page, [sources_event(("soundcloud", "bandcamp"))])

    assert page.locator("#sources .source__pos").all_inner_texts() == ["1", "2", "3", "–", "–"]


def test_the_only_checked_source_is_locked_and_says_why(open_view):
    page = open_view()
    apply(page, SCENES["spotify-sin-cuenta"])

    assert page.locator('[data-source="soulseek"] input').is_disabled()
    assert text(page, "#sources-notice") == "! Es la única marcada: no se puede desmarcar."
    assert text(page, "#sl-note") == "! Soulseek marcado sin cuenta: se saltará."
    assert page.is_disabled("#btn-test")


@pytest.mark.parametrize(
    ("name", "message", "css", "disabled", "busy"),
    [
        ("busy", "Probando…", "note", True, True),
        ("ok", "✓ Conectado como discos_rip.", "note--ok", False, False),
        ("error", "✗ Error: usuario o contraseña incorrectos.", "note--err", False, False),
    ],
)
def test_soulseek_test_states(open_view, name, message, css, disabled, busy):
    page = open_view()
    apply(page, idle("audio", soulseek_test(name, message, enabled=not disabled)))

    assert text(page, "#test-result") == message
    assert css in page.get_attribute("#test-result", "class")
    assert page.is_disabled("#btn-test") is disabled
    assert (page.get_attribute("#btn-test", "aria-busy") is not None) is busy


def test_action_buttons_call_their_api_method(open_view):
    page = open_view()
    apply(page, [state("idle", "audio")])
    for selector in ("#btn-paste", "#btn-browse", "#btn-open", "#btn-copy-log", "#btn-test"):
        page.click(selector)
    apply(page, [state("running", "audio")])
    page.click("#btn-cancel")

    names = [c[0] for c in calls(page) if c[0] != "ready"]
    assert names == ["paste", "browse_folder", "open_folder", "copy_log", "test_soulseek", "cancel"]
    assert text(page, "#copy-label") == "copiada"


def test_api_error_is_shown_in_the_log(open_view):
    page = open_view()
    page.evaluate("window.__returns.open_folder = {error: 'La carpeta no existe.'}")
    page.click("#btn-open")

    page.wait_for_function("document.querySelector('#log').innerText.includes('La carpeta no existe.')")
    assert "log__item--err" in page.get_attribute("#log li:last-child", "class")


def test_choosing_a_tab_tells_python_and_python_has_the_last_word(open_view):
    page = open_view()
    page.click("#tab-audio")
    assert calls(page, "set_option") == [["tab", "audio"]]
    assert page.get_attribute("body", "data-tab") == "audio"

    apply(page, [state("running", "video", elapsed=6)])
    assert page.get_attribute("body", "data-tab") == "video"


def test_url_placeholder_follows_the_tab(open_view):
    page = open_view()
    page.click("#tab-audio")

    assert page.get_attribute("#url", "placeholder") == "Pega un enlace de audio, canción, álbum o playlist"


def test_queue_list_and_removal(open_view):
    page = open_view()
    assert page.locator("#p-queue").is_hidden()
    apply(page, [state("running", "audio", [QUEUE_YT, QUEUE_BC])])

    assert page.locator("#queue .queue__svc").all_inner_texts() == ["YouTube", "Bandcamp"]
    assert text(page, "#queue-count") == "2 enlaces"
    page.locator("#queue li").nth(0).click()
    page.keyboard.press("Delete")
    assert calls(page, "remove_queued") == [[0]]


# --- Línea de detección -----------------------------------------------------


def test_a_post_with_two_videos_offers_one_or_both_and_marks_both(open_view):
    page = open_view()
    url = "https://x.com/alguien/status/1"
    page.fill("#url", url)
    apply(page, [link(url, site="X", title="Un post", count=2, is_list=True, list_kind="post")])

    assert page.is_visible("#detect-row")
    assert text(page, "#detect-text") == "X · post con 2 vídeos"
    assert page.locator("#detect-radios .check").all_inner_texts() == ["solo el primero", "los 2"]
    assert page.locator('#detect-radios input[value="all"]').is_checked()

    page.click("#btn-go")
    assert calls(page, "submit") == [[url, "all"]]


def test_a_youtube_playlist_marks_only_the_first_and_submits_one(open_view):
    page = open_view()
    url = "https://www.youtube.com/playlist?list=PL1"
    page.fill("#url", url)
    apply(page, [link(url, site="YouTube", title="Éxitos", count=34, is_list=True)])

    assert text(page, "#detect-text") == "YouTube · playlist «Éxitos» · 34 vídeos"
    assert page.locator('#detect-radios input[value="one"]').is_checked()

    page.click("#btn-go")
    assert calls(page, "submit") == [[url, "one"]]


def test_audio_adds_the_album_scope_and_submits_it(open_view):
    page = open_view()
    url = "https://x.com/alguien/status/2"
    page.fill("#url", url)
    apply(page, [link(url, site="X", count=2, is_list=True, list_kind="post")])
    page.click("#tab-audio")

    assert page.locator("#detect-radios .check").all_inner_texts() == ["solo el primero", "los 2", "como álbum"]
    page.check('#detect-radios input[value="album"]')
    page.click("#btn-go")

    assert calls(page, "submit") == [[url, "album"]]


def test_a_video_inside_a_playlist_offers_this_one_or_the_whole_list(open_view):
    page = open_view()
    url = "https://www.youtube.com/watch?v=abc&list=PL1"
    page.fill("#url", url)
    apply(page, [link(url, site="YouTube", title="Una canción", has_list_param=True)])

    assert text(page, "#detect-text") == "YouTube · «Una canción» · está en una playlist"
    assert page.locator("#detect-radios .check").all_inner_texts() == ["solo este", "la playlist entera"]
    assert page.locator('#detect-radios input[value="one"]').is_checked()


def test_a_music_link_says_album_and_has_no_scope(open_view):
    page = open_view()
    url = "https://open.spotify.com/album/abc"
    page.fill("#url", url)
    apply(page, [link(url, site="Spotify", count=1, music=True)])

    assert text(page, "#detect-text") == "Spotify · álbum"
    assert page.locator("#detect-radios .check").count() == 0


def test_a_link_result_for_another_url_is_ignored(open_view):
    page = open_view()
    page.fill("#url", "https://x.com/uno")
    apply(page, [link("https://x.com/otro", site="X", count=2, is_list=True, list_kind="post")])

    assert text(page, "#detect-text") == "analizando…"

    apply(page, [link("https://x.com/uno", site="YouTube", title="Este", count=1)])
    assert text(page, "#detect-text") == "YouTube · «Este»"


def test_an_unrecognised_link_warns_without_blocking_download(open_view):
    page = open_view()
    page.fill("#url", "https://raro")
    apply(page, [link("https://raro", error="Unsupported URL")])

    assert text(page, "#detect-text") == "no se reconoce: Unsupported URL"
    assert "note--warn" in page.get_attribute("#detect-text", "class")
    assert page.is_enabled("#btn-go")


def test_trim_field_error_marks_its_field(open_view):
    page = open_view()
    apply(page, [dict(type="field_error", field="trim_from", text="Formato de recorte no válido.")])

    assert page.get_attribute("#trim-from", "aria-invalid") == "true"
    assert text(page, "#trim-error") == "✗ Formato de recorte no válido."


def test_with_a_job_running_the_destination_collapses_to_one_line(open_view):
    page = open_view()
    apply(page, [state("running", "video"), job(total=1)])
    assert page.is_hidden("#dest-full")
    assert page.is_visible("#dest-compact")
    compact = text(page, "#dest-compact-text")
    assert compact.startswith("guarda en ")
    assert "al terminar: sonido" in compact

    page.click("#btn-dest-change")
    assert page.is_visible("#dest-full")
    assert page.is_hidden("#dest-compact")


def test_an_empty_queue_does_not_take_space(open_view):
    page = open_view()
    assert page.is_hidden("#p-queue")
    assert "no-queue" in page.get_attribute(".dock", "class")

    apply(page, [state("running", "video", [QUEUE_YT])])
    assert page.is_visible("#p-queue")
    assert "no-queue" not in page.get_attribute(".dock", "class")


# --- Diálogos ---------------------------------------------------------------


def open_dialogs(page):
    return page.locator("dialog[open]").evaluate_all("(nodes) => nodes.map((n) => n.id)")


def answers(page):
    """Respuestas definitivas: lo que lleva `preview` solo pide recalcular la carpeta."""
    return [c for c in calls(page, "answer") if not (isinstance(c[1], dict) and c[1].get("preview"))]


def test_album_dialog_fills_and_answers_and_only_python_closes_it(open_view):
    page = open_view()
    apply(page, [dialog("album", ALBUM_DATA, 5)])

    assert open_dialogs(page) == ["dlg-album"]
    assert page.evaluate("document.activeElement.id") == "ca-artist"
    assert page.input_value("#ca-album") == "Airdrawndagger"
    assert page.is_visible("#ca-warning")
    assert page.get_attribute("#ca-cover", "src").startswith("data:")
    page.select_option("#ca-artist", "Alexander Coe")
    page.click("#dlg-album [data-accept]")

    assert answers(page) == [[5, {"artist": "Alexander Coe", "album": "Airdrawndagger", "year": "2002"}]]
    assert open_dialogs(page) == ["dlg-album"]
    apply(page, [dict(type="dialog_close", id=5)])
    assert open_dialogs(page) == []


def test_typing_asks_python_for_the_folder_and_shows_what_it_answers(open_view):
    page = open_view()
    apply(page, [dialog("album", ALBUM_DATA, 5)])
    page.fill("#ca-year", "1999")

    assert calls(page, "answer") == [[5, {"artist": "Sasha", "album": "Airdrawndagger", "year": "1999", "preview": True}]]
    assert answers(page) == []
    apply(page, [dict(type="dialog_update", id=5, data={"folder": "Sasha - 1999 - Airdrawndagger"})])
    assert text(page, "#ca-folder") == "Sasha - 1999 - Airdrawndagger"


def test_dialog_without_cover_says_so(open_view):
    page = open_view()
    apply(page, [dialog("album", {**ALBUM_DATA, "cover": None})])

    assert page.is_hidden("#ca-cover")
    assert text(page, "#ca-nocover") == "sin portada"


def test_rejected_field_is_marked_and_explained(open_view):
    page = open_view()
    apply(page, [dialog("album", ALBUM_DATA, 5)])
    apply(page, [dict(type="dialog_update", id=5, data={"error": "El año debe tener 4 cifras.", "field": "year"})])

    assert open_dialogs(page) == ["dlg-album"]
    assert text(page, "#ca-error") == "El año debe tener 4 cifras."
    assert page.get_attribute("#ca-year", "aria-invalid") == "true"
    assert page.evaluate("document.activeElement.id") == "ca-year"


def test_playlist_dialog_answers_and_chooses_image(open_view):
    page = open_view()
    apply(page, [dialog("playlist", {**PLAYLIST_DATA, "cover": None}, 6)])

    assert page.evaluate("document.activeElement.id") == "cp-name"
    assert text(page, "#cp-warning").startswith("! Spotify solo dio 100")
    page.click("#btn-cover")
    assert calls(page, "choose_image") == [[6]]
    apply(page, [dict(type="dialog_update", id=6, data={"loading": True, "choose_label": "Cargando…"})])
    assert text(page, "#btn-cover") == "Cargando…"
    assert page.is_disabled("#btn-cover")
    apply(page, [dict(type="dialog_update", id=6, data={"loading": False, "choose_label": "Elegir imagen…", "cover": COVER})])
    assert page.is_visible("#cp-cover")
    assert page.is_enabled("#btn-cover")
    page.click("#dlg-playlist [data-accept]")

    assert answers(page) == [[6, {"name": "Lo mejor del verano", "year": "2026", "artist": "Various Artists"}]]


def test_artist_dialog_answers_a_candidate_or_other(open_view):
    page = open_view()
    apply(page, [dialog("artist", ARTIST_DATA, 7)])
    page.locator('#artists input[value="Alexander Coe"]').check()
    page.click("#dlg-artist [data-accept]")
    apply(page, [dict(type="dialog_close", id=7), dialog("artist", ARTIST_DATA, 8)])
    page.fill("#artist-other-name", "Otra")
    page.click("#dlg-artist [data-accept]")

    assert answers(page) == [[7, "Alexander Coe"], [8, "Otra"]]


def test_artist_other_empty_is_rejected_by_python(open_view):
    page = open_view()
    apply(page, [dialog("artist", ARTIST_DATA, 7)])
    page.check("#artist-other")
    page.click("#dlg-artist [data-accept]")
    apply(page, [dict(type="dialog_update", id=7, data={"error": "Escribe el nombre del artista.", "field": "artist"})])

    assert answers(page) == [[7, ""]]
    assert open_dialogs(page) == ["dlg-artist"]
    assert text(page, "#artist-error") == "Escribe el nombre del artista."


def test_queue_dialog_focus_starts_on_the_safe_choice_and_answers(open_view):
    page = open_view()
    apply(page, [dialog("queue", QUEUE_DATA, 9)])

    assert text(page, "#queue-title") == "3 pistas no bajarán de inmediato"
    assert page.locator("#queuelist li").count() == 4
    assert page.evaluate("document.activeElement.textContent") == "Esperar en Soulseek"
    page.click("#dlg-queue [data-accept]")
    page.click("#dlg-queue [data-cancel]")

    assert answers(page) == [[9, "alternativa"], [9, "esperar"]]


def review_row(page, number):
    return page.locator(f"#review .review__item[data-index='{number}']")


def test_review_dialog_paints_each_item(open_view):
    page = open_view()
    apply(page, [dialog("review", REVIEW_DATA)])

    assert page.locator("#review .review__num").all_inner_texts() == ["05", "08", "10", "11"]
    assert text(page, "#review-count") == "4 pistas necesitan revisión"
    assert text(page, "#review-note").startswith("Escucha la original")
    assert text(page, "#review-skip-all") == "Saltar todas"
    assert text(page, "#review-sum") == "3 para descargar · 1 saltada"
    missing = review_row(page, 11)
    assert "Sin candidatos." in missing.inner_text()
    assert missing.locator('[data-role="skip"]').is_checked()
    assert review_row(page, 5).locator('[data-role="original"]').inner_text() == "Sin muestra"
    assert review_row(page, 5).locator('[data-role="original"]').is_disabled()


def test_review_listen_is_disabled_on_soulseek(open_view):
    page = open_view()
    apply(page, [dialog("review", REVIEW_DATA)])
    row = review_row(page, 8)
    listen = row.locator('[data-role="listen"]')

    assert listen.is_disabled()
    row.locator('[data-role="option"]').select_option("1")
    assert listen.is_enabled()


def test_review_player_calls_and_labels_come_from_python(open_view):
    page = open_view()
    apply(page, [dialog("review", REVIEW_DATA, 11)])
    row = review_row(page, 10)
    row.locator('[data-role="option"]').select_option("1")
    row.locator('[data-role="listen"]').click()
    row.locator('[data-role="original"]').click()
    assert calls(page, "play") == [["choice", 10, 1], ["original", 10, None]]

    original = row.locator('[data-role="original"]')
    player = {"kind": "original", "track_index": 10, "error": ""}
    apply(page, [dict(type="dialog_update", id=11, data={"player": {**player, "state": "playing", "label": "■ Parar"}})])
    assert original.inner_text() == "■ Parar"
    apply(page, [dict(type="dialog_update", id=11, data={"player": {**player, "state": "error", "label": "▶ Original", "error": "sin audio"}})])
    assert original.inner_text() == "▶ Original"
    assert "sin audio" in row.inner_text()


def test_review_listen_plays_the_pasted_link(open_view):
    page = open_view()
    apply(page, [dialog("review", REVIEW_DATA, 11)])
    row = review_row(page, 11)
    assert row.locator('[data-role="listen"]').is_disabled()

    row.locator('[data-role="url"]').fill("https://otra")
    row.locator('[data-role="listen"]').click()

    assert calls(page, "play") == [["link", 11, "https://otra"]]


def test_review_answers_every_decision_with_the_fields_of_the_controller(open_view):
    page = open_view()
    apply(page, [dialog("review", REVIEW_DATA, 12)])
    review_row(page, 5).locator('[data-role="skip"]').check()
    review_row(page, 8).locator('[data-role="option"]').select_option("1")
    review_row(page, 11).locator('[data-role="url"]').fill("https://otra")
    assert text(page, "#review-sum") == "3 para descargar · 1 saltada"
    page.click("#dlg-review [data-accept]")

    assert answers(page) == [[12, [
        {"index": 5, "candidate": 0, "link": "", "skip": True},
        {"index": 8, "candidate": 1, "link": "", "skip": False},
        {"index": 10, "candidate": 0, "link": "", "skip": False},
        {"index": 11, "candidate": None, "link": "https://otra", "skip": False},
    ]]]


def test_review_without_a_preselected_option_answers_no_candidate(open_view):
    page = open_view()
    item = review_item(3, "Magnetic North", "5:18", "no encontrada", [web_match("YouTube · Magnetic North")], selected=None, skip=True)
    apply(page, [dialog("review", {**REVIEW_DATA, "items": [item]}, 13)])
    page.click("#dlg-review [data-accept]")

    assert answers(page) == [[13, [{"index": 3, "candidate": None, "link": "", "skip": True}]]]


def test_review_shows_row_errors_and_blocks_while_checking_links(open_view):
    page = open_view()
    apply(page, [dialog("review", REVIEW_DATA, 14)])
    apply(page, [dict(type="dialog_update", id=14, data={"checking": True, "summary": "Comprobando enlaces…"})])
    assert text(page, "#review-sum") == "Comprobando enlaces…"
    assert page.is_disabled("#dlg-review [data-accept]")

    apply(page, [dict(type="dialog_update", id=14, data={"checking": False, "errors": [{"index": 10, "text": "Ese enlace no vale."}]})])
    assert page.is_enabled("#dlg-review [data-accept]")
    assert text(page, "#review-sum") == "3 para descargar · 1 saltada"
    assert "Ese enlace no vale." in review_row(page, 10).inner_text()


def test_review_skip_all_answers_null(open_view):
    page = open_view()
    apply(page, [dialog("review", REVIEW_DATA, 13)])
    page.click("#dlg-review [data-cancel]")

    assert answers(page) == [[13, None]]


@pytest.mark.parametrize(
    ("kind", "data", "value"),
    [
        ("album", ALBUM_DATA, None), ("playlist", PLAYLIST_DATA, None), ("artist", ARTIST_DATA, None),
        ("review", REVIEW_DATA, None), ("queue", QUEUE_DATA, "esperar"),
    ],
)
def test_escape_answers_each_dialog_with_its_cancel_value(open_view, kind, data, value):
    page = open_view()
    apply(page, [dialog(kind, data, 20)])
    page.keyboard.press("Escape")

    assert answers(page) == [[20, value]]
    assert calls(page, "cancel") == []


def test_dialog_close_from_python_closes_without_answering(open_view):
    page = open_view()
    apply(page, [dialog("album", ALBUM_DATA, 30), dict(type="dialog_close", id=99)])
    assert open_dialogs(page) == ["dlg-album"]

    apply(page, [dict(type="dialog_close", id=30)])

    assert open_dialogs(page) == []
    assert calls(page, "answer") == []


# --- Teclado ----------------------------------------------------------------


@pytest.mark.parametrize(("key", "tab"), [("Control+1", "video"), ("Control+2", "audio")])
def test_ctrl_number_selects_the_tab_and_focuses_it(open_view, key, tab):
    page = open_view()
    page.locator("#url").focus()
    page.keyboard.press(key)

    assert page.get_attribute("body", "data-tab") == tab
    assert page.evaluate("document.activeElement.id") == f"tab-{tab}"


@pytest.mark.parametrize(
    ("key", "focused"),
    [("Control+3", "btn-dest-change"), ("Control+4", "queue"), ("Control+5", "transfers-scroll"), ("Control+6", "btn-copy-log")],
)
def test_ctrl_number_focuses_each_panel(open_view, key, focused):
    page = open_view()
    apply(page, [job(total=1), track(0), state("running", "audio", [QUEUE_YT])])
    page.locator("#url").focus()
    page.keyboard.press(key)

    assert page.evaluate("document.activeElement.id") == focused


def test_ctrl_6_at_rest_reaches_the_log(open_view):
    page = open_view()
    page.locator("#url").focus()
    page.keyboard.press("Control+6")

    assert page.evaluate("document.activeElement.id") == "btn-copy-log"


@pytest.mark.parametrize(
    ("key", "method", "state_name"),
    [
        ("Alt+d", "submit", "idle"),
        ("Alt+c", "cancel", "running"),
        ("Alt+p", "paste", "idle"),
        ("Alt+e", "browse_folder", "idle"),
        ("Alt+a", "open_folder", "idle"),
        ("Alt+r", "test_soulseek", "idle"),
        ("Alt+b", "copy_log", "idle"),
    ],
)
def test_alt_keys_press_their_action(open_view, key, method, state_name):
    page = open_view()
    apply(page, [state(state_name, "audio")])
    page.keyboard.press(key)

    assert len(calls(page, method)) == 1


def test_enter_in_the_link_field_submits(open_view):
    page = open_view()
    page.fill("#url", "https://a")
    page.press("#url", "Enter")

    assert calls(page, "submit") == [["https://a", ""]]


def test_enter_in_the_account_probes_instead_of_downloading(open_view):
    page = open_view()
    page.click("#tab-audio")
    page.press("#sl-pass", "Enter")

    assert calls(page, "test_soulseek") == [[]]
    assert calls(page, "submit") == []


def test_enter_on_a_button_only_presses_that_button(open_view):
    page = open_view()
    page.locator("#btn-paste").focus()
    page.keyboard.press("Enter")

    assert calls(page, "paste") == [[]]
    assert calls(page, "submit") == []


def test_enter_elsewhere_downloads(open_view):
    page = open_view()
    page.locator("#folder").focus()
    page.keyboard.press("Enter")

    assert len(calls(page, "submit")) == 1


def test_escape_cancels_a_running_job_and_does_nothing_at_rest(open_view):
    page = open_view()
    page.keyboard.press("Escape")
    assert calls(page, "cancel") == []

    apply(page, [state("running", "audio")])
    page.keyboard.press("Escape")
    assert calls(page, "cancel") == [[]]


def test_ctrl_c_in_the_log_copies_it_all_without_selection(open_view):
    page = open_view()
    page.locator("#log-scroll").focus()
    page.keyboard.press("Control+c")

    assert calls(page, "copy_log") == [[]]


def test_ctrl_c_with_a_selection_is_left_to_the_browser(open_view):
    page = open_view()
    page.locator("#log-scroll").focus()
    page.evaluate("getSelection().selectAllChildren(document.querySelector('#log'))")
    page.keyboard.press("Control+c")

    assert calls(page, "copy_log") == []


def test_context_menu_of_the_log_copies(open_view):
    page = open_view()
    page.click("#log-scroll", button="right")
    assert page.is_visible("#log-menu-copy")

    page.click("#log-menu-copy")

    assert calls(page, "copy_log") == [[]]
    assert page.is_hidden("#log-menu-copy")


def test_alt_keys_do_nothing_on_a_disabled_button(open_view):
    page = open_view()
    page.keyboard.press("Alt+c")

    assert calls(page, "cancel") == []


def test_alt_o_folds_options_only_while_there_is_a_job(open_view):
    page = open_view()
    page.keyboard.press("Alt+o")
    assert page.is_visible("#src-options")

    apply(page, [state("running", "video")])
    assert page.is_hidden("#src-options")
    page.keyboard.press("Alt+o")
    assert page.is_visible("#src-options")
    assert page.get_attribute("#toggle-options", "aria-expanded") == "true"
    page.keyboard.press("Alt+o")
    assert page.is_hidden("#src-options")


def test_arrows_move_between_tabs_with_a_single_tab_stop(open_view):
    page = open_view()
    page.locator("#tab-video").focus()
    page.keyboard.press("ArrowRight")
    assert page.evaluate("document.activeElement.id") == "tab-audio"
    page.keyboard.press("ArrowRight")
    assert page.evaluate("document.activeElement.id") == "tab-video"
    page.keyboard.press("ArrowLeft")
    assert page.evaluate("document.activeElement.id") == "tab-audio"
    assert page.locator(".tab[tabindex='0']").count() == 1


def test_arrow_keys_scroll_the_focused_panel(open_view):
    page = open_view()
    apply(page, [log("10:00:00", "j", "info", f"Línea {n}.") for n in range(60)])
    page.evaluate("document.querySelector('#log-scroll').scrollTop = 0")
    page.locator("#log-scroll").focus()
    page.keyboard.press("PageDown")

    page.wait_for_function("document.querySelector('#log-scroll').scrollTop > 0")


def test_split_is_only_shown_with_the_transfers_table(open_view):
    page = open_view()
    assert page.is_hidden("#split")

    apply(page, [state("running", "audio", [], 2), job(total=1)])

    split = page.locator("#split")
    assert split.is_visible()
    assert split.get_attribute("role") == "separator"
    assert split.get_attribute("aria-orientation") == "horizontal"
    assert split.get_attribute("aria-controls") == "p-log"
    assert split.get_attribute("aria-label") == "Tamaño de la bitácora"
    assert split.get_attribute("tabindex") == "0"
    assert page.evaluate("document.querySelector('#p-transfers').nextElementSibling.id") == "split"
    assert page.evaluate("document.querySelector('#split').nextElementSibling.id") == "p-log"


def test_dragging_the_split_changes_whole_lines_and_saves_the_value(open_view):
    page = open_view()
    start_music_job(page)
    lh = line_px(page)
    before = int(page.get_attribute("#split", "aria-valuenow"))

    drag_split(page, -2 * lh)

    after = int(page.get_attribute("#split", "aria-valuenow"))
    assert after == before + 2
    assert abs(log_lines(page) - after) < 0.01
    assert calls(page, "set_option")[-1] == ["log_lines", after]


def test_dragging_the_split_stops_at_three_lines_in_both_panels(open_view):
    page = open_view()
    start_music_job(page)
    lh = line_px(page)

    drag_split(page, 1000)
    assert int(page.get_attribute("#split", "aria-valuenow")) == 3
    assert log_lines(page) == 3
    assert page.evaluate("document.querySelector('#transfers-scroll').clientHeight") >= 4 * lh

    drag_split(page, -1000)
    assert int(page.get_attribute("#split", "aria-valuenow")) == int(page.get_attribute("#split", "aria-valuemax"))
    assert page.evaluate("document.querySelector('#transfers-scroll').clientHeight") >= 4 * lh
    assert log_lines(page) >= 3


def test_split_keyboard_moves_by_lines_and_saves_each_step(open_view):
    page = open_view()
    start_music_job(page)
    page.locator("#split").focus()

    start = int(page.get_attribute("#split", "aria-valuenow"))
    maximum = int(page.get_attribute("#split", "aria-valuemax"))

    page.keyboard.press("ArrowUp")
    assert int(page.get_attribute("#split", "aria-valuenow")) == start + 1
    assert calls(page, "set_option")[-1] == ["log_lines", start + 1]

    page.keyboard.press("PageUp")
    assert int(page.get_attribute("#split", "aria-valuenow")) == min(start + 6, maximum)
    assert calls(page, "set_option")[-1] == ["log_lines", min(start + 6, maximum)]

    page.keyboard.press("Home")
    assert int(page.get_attribute("#split", "aria-valuenow")) == 3
    assert calls(page, "set_option")[-1] == ["log_lines", 3]

    page.keyboard.press("End")
    assert int(page.get_attribute("#split", "aria-valuenow")) == maximum
    assert calls(page, "set_option")[-1] == ["log_lines", maximum]

    page.keyboard.press("ArrowDown")
    assert int(page.get_attribute("#split", "aria-valuenow")) == maximum - 1


def test_ready_applies_the_saved_log_lines(open_view):
    options = {**real_snapshot()["options"], "log_lines": 5}
    page = open_view(snapshot={"options": options})
    start_music_job(page)

    assert int(page.get_attribute("#split", "aria-valuenow")) == 5
    assert log_lines(page) == 5


def test_saved_log_lines_do_not_pin_the_log_when_the_table_is_hidden(open_view):
    options = {**real_snapshot()["options"], "log_lines": 5}
    page = open_view(snapshot={"options": options})

    assert page.is_hidden("#split")
    fit = page.evaluate("""() => {
      const work = document.querySelector('#work').getBoundingClientRect();
      const log = document.querySelector('#p-log').getBoundingClientRect();
      const keys = document.querySelector('#keys').getBoundingClientRect();
      return {
        lines: document.querySelector('#log-scroll').clientHeight / parseFloat(getComputedStyle(document.querySelector('#log')).lineHeight),
        logBottom: log.bottom,
        workBottom: work.bottom,
        keysTop: keys.top,
      };
    }""")
    assert fit["lines"] % 1 == 0
    assert fit["logBottom"] <= fit["workBottom"] + 0.5
    assert fit["logBottom"] <= fit["keysTop"] + 0.5


def test_double_click_on_the_split_returns_to_the_default_size(open_view):
    page = open_view()
    start_music_job(page)
    default = int(page.get_attribute("#split", "aria-valuenow"))
    drag_split(page, -2 * line_px(page))
    assert int(page.get_attribute("#split", "aria-valuenow")) != default

    page.dblclick("#split")

    assert int(page.get_attribute("#split", "aria-valuenow")) == default
    assert calls(page, "set_option")[-1] == ["log_lines", 0]


def test_resizing_keeps_the_log_lines_or_clamps_them_to_the_minimum(open_view):
    options = {**real_snapshot()["options"], "log_lines": 10}
    page = open_view(snapshot={"options": options})
    start_music_job(page)

    page.set_viewport_size({"width": 1280, "height": 1100})

    settle(page)
    big = int(page.get_attribute("#split", "aria-valuenow"))
    assert big == min(10, int(page.get_attribute("#split", "aria-valuemax")))

    page.set_viewport_size({"width": 1040, "height": 844})

    settle(page)
    now = int(page.get_attribute("#split", "aria-valuenow"))
    assert now == int(page.get_attribute("#split", "aria-valuemax"))
    assert now >= 3
    assert log_lines(page) >= 3
    assert page.evaluate("document.querySelector('#transfers-scroll').clientHeight") >= 4 * line_px(page)


def test_f1_opens_help_and_escape_closes_it_without_answering(open_view):
    page = open_view()
    page.keyboard.press("F1")
    assert open_dialogs(page) == ["dlg-keys"]
    assert page.evaluate("document.activeElement.textContent") == "Cerrar"

    page.keyboard.press("Escape")

    assert open_dialogs(page) == []
    assert calls(page, "answer") == []


def test_the_sign_opens_about_and_escape_returns_the_focus(open_view):
    page = open_view()
    page.click("#btn-about")

    assert open_dialogs(page) == ["dlg-about"]
    assert page.inner_text("#about-name") == f"{about.NAME} {about.VERSION}"
    assert page.inner_text("#about-synopsis") == about.SINOPSIS_PROGRAMA
    assert page.inner_text("#about-text") == about.DESARROLLO_PROGRAMA
    assert page.evaluate("document.querySelector('#about-sign').classList.contains('is-playing')")
    page.click("#about-link")
    assert calls(page, "open_repository") == [[]]
    assert open_dialogs(page) == ["dlg-about"]

    page.keyboard.press("Escape")

    assert open_dialogs(page) == []
    assert page.evaluate("document.activeElement.id") == "btn-about"
    assert calls(page, "answer") == []


def test_the_close_button_of_about_closes_it(open_view):
    page = open_view()
    page.click("#btn-about")
    page.click("#dlg-about [data-cancel]")
    assert open_dialogs(page) == []


def test_the_sign_is_still_until_the_pointer_enters_and_stops_alone(open_view):
    page = open_view()
    running = "document.querySelector('#btn-about svg').getAnimations({subtree: true}).length"
    assert page.evaluate(running) == 0
    page.hover("#btn-about")
    assert page.evaluate(running) > 0
    page.wait_for_function("!document.querySelector('#btn-about').classList.contains('is-playing')")
    assert page.evaluate(running) == 0


def test_help_over_a_dialog_returns_to_it(open_view):
    page = open_view()
    apply(page, [dialog("album", ALBUM_DATA, 40)])
    page.keyboard.press("F1")
    page.keyboard.press("Escape")

    assert open_dialogs(page) == ["dlg-album"]
    assert calls(page, "answer") == []


@pytest.mark.parametrize(
    ("kind", "data"),
    [("album", ALBUM_DATA), ("playlist", PLAYLIST_DATA), ("review", REVIEW_DATA), ("queue", QUEUE_DATA), ("artist", ARTIST_DATA)],
)
def test_focus_stays_inside_the_open_dialog(open_view, kind, data):
    page = open_view()
    apply(page, [dialog(kind, data)])
    inside = "document.activeElement.closest('dialog[open]') !== null"

    for _ in range(40):
        page.keyboard.press("Tab")
        assert page.evaluate(inside)
    for _ in range(40):
        page.keyboard.press("Shift+Tab")
        assert page.evaluate(inside)


def test_shortcuts_do_not_reach_the_page_behind_a_dialog(open_view):
    page = open_view()
    apply(page, [dialog("album", ALBUM_DATA)])
    page.keyboard.press("Control+3")
    page.keyboard.press("Alt+p")

    assert page.get_attribute("body", "data-tab") == "video"
    assert calls(page, "paste") == []


def test_enter_in_a_field_accepts_the_dialog(open_view):
    page = open_view()
    apply(page, [dialog("playlist", PLAYLIST_DATA, 50)])
    page.press("#cp-name", "Enter")

    assert len(calls(page, "answer")) == 1


def test_footer_keys_follow_the_moment(open_view):
    page = open_view()
    assert "pegar" in text(page, "#keys")
    apply(page, [dialog("queue", QUEUE_DATA, 60)])
    assert "aceptar" in text(page, "#keys")
    apply(page, [dict(type="dialog_close", id=60), state("running", "audio")])
    assert "cancelar" in text(page, "#keys")


def test_page_itself_never_scrolls(open_view):
    page = open_view(viewport={"width": 1040, "height": 844})
    show_scene(page, "album-en-vivo")

    assert page.evaluate("document.documentElement.scrollHeight <= innerHeight")


@pytest.mark.parametrize("viewport", [{"width": 1040, "height": 844}, {"width": 1085, "height": 940}])
def test_the_sources_row_never_cuts_a_source(open_view, viewport):
    page = open_view(viewport=viewport)
    show_scene(page, "album-todo-en-cola")

    fit = page.evaluate("""() => {
      const row = document.querySelector('#sum-ladder').getBoundingClientRect();
      return [...document.querySelectorAll('#sum-ladder .ladder__step')].map((step) => {
        const box = step.getBoundingClientRect();
        return { text: step.textContent, fits: box.right <= row.right && box.bottom <= row.bottom };
      });
    }""")

    assert len(fit) == 5
    assert [step["text"] for step in fit if not step["fits"]] == []
    assert page.evaluate("document.documentElement.scrollHeight <= innerHeight")


def test_the_url_field_has_the_focus_when_the_window_opens(open_view):
    page = open_view()

    assert page.evaluate("document.activeElement.id") == "url"


def test_trimmed_log_lines_leave_the_id_index(open_view):
    page = open_view(snapshot={"log_limit": 3})
    apply(page, [{**log("10:00:00", "j", "info", f"Línea {n}."), "id": n} for n in range(5)])

    assert page.evaluate("[...view.logItems.keys()]") == [2, 3, 4]


def test_resent_open_dialog_keeps_what_the_user_wrote(open_view):
    page = open_view()
    apply(page, [dialog("album", ALBUM_DATA, 5)])
    field = page.locator("#dlg-album input[type=text]").first
    field.fill("Escrito a mano")
    apply(page, [dialog("album", ALBUM_DATA, 5)])

    assert field.input_value() == "Escrito a mano"
    assert page.locator("dialog[open]").count() == 1


def test_missing_reason_is_readable_even_if_it_is_cut(open_view):
    page = open_view()
    show_scene(page, "final-fallos")

    reason = page.locator(".miss:not(.miss--head) span:last-child").first
    assert reason.get_attribute("title") == reason.inner_text()


# --- menú contextual de filas fallidas o saltadas ----------------------------


def failed_row(page):
    apply(page, [state("running", "audio"), job(total=1), track(0, "fallida", error="DRM")])
    return page.locator("#transfers tr").first


def test_context_menu_of_a_failed_row_retries_in_soulseek(open_view):
    page = open_view()
    row = failed_row(page)

    row.click(button="right")
    assert page.is_visible("#row-menu")
    page.click("#row-menu-soulseek")

    assert calls(page, "retry_track") == [[0, "soulseek"]]
    assert page.is_hidden("#row-menu")


def visible_row_menu(page):
    return page.locator("#row-menu .btn:visible").all_inner_texts()


def done_row(page, index=0):
    apply(page, [state("running", "audio"), job(total=1), track(index, "lista", path=f"D:/Música/pista-{index}.flac")])
    return page.locator("#transfers tr").first


def test_context_menu_of_a_done_row_opens_file_and_folder(open_view):
    page = open_view()
    row = done_row(page)

    row.click(button="right")
    assert page.is_visible("#row-menu")
    assert visible_row_menu(page) == ["Abrir fichero", "Abrir carpeta que lo contiene"]

    page.click("#row-menu-file")
    assert calls(page, "open_track_file") == [[0]]
    assert page.is_hidden("#row-menu")

    row.click(button="right")
    page.click("#row-menu-folder")
    assert calls(page, "open_track_folder") == [[0]]
    assert page.is_hidden("#row-menu")


def test_double_click_on_a_done_row_opens_the_file_once(open_view):
    page = open_view()
    done_row(page)

    page.locator("#transfers tr").first.dblclick()

    assert calls(page, "open_track_file") == [[0]]
    assert calls(page, "submit") == []


def test_double_click_on_a_source_link_only_opens_the_web_once(open_view):
    page = open_view()
    apply(page, [job(total=1), track(0, "encontrada", source="youtube", url="https://www.youtube.com/watch?v=abc")])

    page.locator("#transfers a.src-link").dblclick()

    assert calls(page, "open_source") == [[0]]
    assert calls(page, "open_track_file") == []


def test_enter_on_a_done_row_opens_the_file_and_on_another_phase_does_nothing(open_view):
    page = open_view()
    done_row(page)
    page.locator("#transfers tr").first.focus()

    page.keyboard.press("Enter")

    assert calls(page, "open_track_file") == [[0]]
    assert calls(page, "submit") == []

    apply(page, [job(total=1), track(0, "bajando", source="youtube", ext=".mp3", fraction=0.5)])
    page.locator("#transfers tr").first.focus()
    page.keyboard.press("Enter")

    assert calls(page, "open_track_file") == [[0]]
    assert calls(page, "submit") == []


def test_escape_with_the_row_menu_open_does_not_cancel_the_job(open_view):
    page = open_view()
    row = failed_row(page)
    row.click(button="right")
    assert page.is_visible("#row-menu")

    page.keyboard.press("Escape")

    assert calls(page, "cancel") == []
    assert page.is_hidden("#row-menu")


def test_shift_f10_opens_the_row_menu_and_link_asks_for_an_url(open_view):
    page = open_view()
    row = failed_row(page)
    row.focus()
    page.keyboard.press("Shift+F10")
    assert page.is_visible("#row-menu-link")
    page.evaluate("window.prompt = () => 'https://ejemplo/uno'")

    page.click("#row-menu-link")

    assert calls(page, "retry_track") == [[0, "link", "https://ejemplo/uno"]]


def test_unique_candidate_in_queue_says_so(open_view):
    page = open_view()
    apply(
        page,
        [
            job(total=1),
            track(
                0,
                "en-cola",
                source="soulseek",
                user="ana",
                waited=80,
                wait_limit=180,
                place=3,
                attempts=1,
            ),
        ],
    )

    assert text(page, "#transfers .detail") == (
        "único candidato · esperando turno · puesto 3 · 1:20 de 3:00"
    )


def test_unique_candidate_without_wait_limit_has_no_clock(open_view):
    page = open_view()
    apply(
        page,
        [
            job(total=1),
            track(
                0,
                "en-cola",
                source="soulseek",
                user="ana",
                place=3,
                attempts=1,
            ),
        ],
    )

    assert text(page, "#transfers .detail") == "único candidato · esperando turno · puesto 3"


# --- tareas 8, 9 y 10: líneas enteras, cuenta atrás y cabecera fija -------------


SPLIT_VIEWPORTS = [
    {"width": 1200, "height": 1180},
    {"width": 1085, "height": 940},
    {"width": 1040, "height": 844},
    {"width": 1360, "height": 900},
]

STATUS_TEXTS = [
    "en reposo",
    "en curso",
    "en curso · buscando pistas",
    "en curso · bajando audio",
    "en curso · convirtiendo a MP3",
    "en curso · etiquetando",
    "en curso · trabajando",
    "en curso · bajando vídeo",
    "en curso · convirtiendo a H.264",
    "terminado",
    "incompleto, faltan 120",
    "falló",
    "cancelado",
]
QUEUE_TEXTS = ["vacía", "1 enlace", "100 enlaces"]
TIME_TEXTS = ["—", "999:59"]
PROGRESS_TEXTS = ["—", "25%", "1/2 · 100%"]


def whole_lines(page):
    lh = line_px(page)
    fit = page.evaluate("""() => {
      const head = document.querySelector('#transfers-table thead').getBoundingClientRect().height;
      return {
        table: document.querySelector('#transfers-scroll').clientHeight - head,
        log: document.querySelector('#log-scroll').clientHeight,
      };
    }""")
    return fit["table"], fit["log"], lh


@pytest.mark.parametrize("viewport", SPLIT_VIEWPORTS)
def test_table_and_log_keep_whole_lines_at_every_split_size(open_view, viewport):
    page = open_view(viewport=viewport)
    show_scene(page, "album-en-vivo")
    maximum = int(page.get_attribute("#split", "aria-valuemax"))

    for lines in (3, 4, 5, maximum):
        page.evaluate("(n) => applyLogLines(n)", lines)
        table, log, lh = whole_lines(page)
        assert table % lh == 0
        assert log % lh == 0


@pytest.mark.parametrize("viewport", SPLIT_VIEWPORTS)
@pytest.mark.parametrize("name", ["youtube-video", "spotify-reposo", "video-bajando"])
def test_log_without_table_keeps_whole_lines_and_never_covers_the_shortcuts(open_view, viewport, name):
    page = open_view(viewport=viewport)
    show_scene(page, name)
    _, log, lh = whole_lines(page)
    fit = page.evaluate("""() => {
      const log = document.querySelector('#p-log').getBoundingClientRect();
      const keys = document.querySelector('#keys').getBoundingClientRect();
      return {logBottom: log.bottom, keysTop: keys.top};
    }""")

    assert log % lh == 0
    assert fit["logBottom"] <= fit["keysTop"] + 0.5


def test_dragging_the_split_keeps_whole_lines_in_both_panels(open_view):
    page = open_view(viewport={"width": 1085, "height": 940})
    start_music_job(page)

    for dy in (-72, -24, 48, 24):
        drag_split(page, dy)
        table, log, lh = whole_lines(page)
        assert table % lh == 0
        assert log % lh == 0


def queue_auto(opened_at=None, seconds=30):
    data = {**QUEUE_DATA, "auto_seconds": seconds, "auto_value": "alternativa"}
    if opened_at is not None:
        data["opened_at"] = opened_at
    return data


def test_queue_countdown_uses_opened_at_and_stops_at_zero(open_view):
    page = open_view()
    page.clock.install()
    now = page.evaluate("Date.now()")

    apply(page, [dialog("queue", queue_auto(now / 1000 - 3), 9)])

    assert text(page, "#queue-alternative") == "Usar alternativa · 0:27"
    assert page.get_by_role("button", name="Usar alternativa", exact=True).count() == 1
    assert text(page, "#queue-auto") == "Sin respuesta en 30 s, se usa la alternativa."

    page.clock.run_for(10_000)
    assert text(page, "#queue-alternative") == "Usar alternativa · 0:17"

    page.clock.run_for(40_000)
    assert text(page, "#queue-alternative") == "Usar alternativa · 0:00"
    assert calls(page, "answer") == []


def test_dialog_close_stops_the_queue_countdown(open_view):
    page = open_view()
    page.clock.install()
    now = page.evaluate("Date.now()")
    apply(page, [dialog("queue", queue_auto(now / 1000 - 3), 9)])
    page.clock.run_for(5_000)
    before = text(page, "#queue-alternative")

    apply(page, [dict(type="dialog_close", id=9)])
    page.clock.run_for(10_000)

    assert text(page, "#queue-alternative") == before


def test_queue_without_a_deadline_has_no_countdown_and_keeps_the_safe_focus(open_view):
    page = open_view()
    apply(page, [dialog("queue", queue_auto(seconds=0), 9)])

    assert page.is_hidden("#queue-auto")
    assert page.is_hidden("#queue-countdown")
    assert text(page, "#queue-alternative") == "Usar alternativa"
    assert page.evaluate("document.activeElement.id") == "queue-wait"


def test_queue_without_opened_at_counts_from_receipt(open_view):
    page = open_view()
    page.clock.install()

    apply(page, [dialog("queue", queue_auto(), 9)])

    assert text(page, "#queue-alternative") == "Usar alternativa · 0:30"
    page.clock.run_for(1_000)
    assert text(page, "#queue-alternative") == "Usar alternativa · 0:29"


def test_a_resent_queue_dialog_keeps_its_countdown(open_view):
    page = open_view()
    page.clock.install()
    now = page.evaluate("Date.now()")
    data = queue_auto(now / 1000 - 3)
    apply(page, [dialog("queue", data, 9)])
    page.clock.run_for(10_000)

    apply(page, [dialog("queue", data, 9)])

    assert text(page, "#queue-alternative") == "Usar alternativa · 0:17"


@pytest.mark.parametrize("width, height", [(1040, 940), (1200, 940), (1200, 1040)])
def test_header_columns_do_not_move_with_state_and_queue_texts(open_view, width, height):
    page = open_view(viewport={"width": width, "height": height})
    positions = set()

    for state_text in STATUS_TEXTS:
        for queue_text in QUEUE_TEXTS:
            page.evaluate("""([stateText, queueText]) => {
              document.querySelector('#st-state').textContent = stateText;
              document.querySelector('#st-queue').textContent = queueText;
              fitStats();
            }""", [state_text, queue_text])
            positions.add(page.evaluate("Math.round(document.querySelector('.stat__item:nth-child(3)').getBoundingClientRect().x)"))

    assert len(positions) == 1


def test_known_header_texts_are_not_clipped(open_view):
    page = open_view(viewport={"width": 1040, "height": 940})

    for selector, values in (("#st-state", STATUS_TEXTS), ("#st-queue", QUEUE_TEXTS), ("#st-time", TIME_TEXTS), ("#st-progress", PROGRESS_TEXTS)):
        for value in values:
            page.evaluate("""([selector, value]) => {
              document.querySelector(selector).textContent = value;
              fitStats();
            }""", [selector, value])
            assert page.evaluate("(selector) => document.querySelector(selector).classList.contains('is-clipped')", selector) is False


def test_a_long_header_value_is_clipped_with_its_whole_title(open_view):
    page = open_view(viewport={"width": 1040, "height": 940})
    long_text = "en curso · una etiqueta inventada que no cabe en la columna"

    page.evaluate("""(value) => {
      document.querySelector('#st-state').textContent = value;
      fitStats();
    }""", long_text)

    assert page.evaluate("document.querySelector('#st-state').classList.contains('is-clipped')")
    assert page.get_attribute("#st-state", "title") == long_text

    page.evaluate("""() => {
      document.querySelector('#st-state').textContent = 'en reposo';
      fitStats();
    }""")

    assert page.evaluate("document.querySelector('#st-state').classList.contains('is-clipped')") is False
    assert page.get_attribute("#st-state", "title") is None


# La franja panorámica es la cabecera a cualquier tamaño: W = ancho de la cabecera / 3.
@pytest.mark.parametrize("width, height, W", [
    (1040, 844, 338), (1280, 1000, 418), (1360, 1000, 445), (1600, 999, 525), (1600, 1000, 525), (1920, 1000, 525),
])
def test_the_header_is_the_panoramic_strip_with_the_text_inside(open_view, width, height, W):
    page = open_view(viewport={"width": width, "height": height})
    for selector, value in (("#st-state", "en curso · convirtiendo a H.264"), ("#st-queue", QUEUE_TEXTS[-1])):
        page.evaluate("([s, v]) => { document.querySelector(s).textContent = v; fitStats(); }", [selector, value])
    fit = page.evaluate("""() => {
      const r = (s) => document.querySelector(s).getBoundingClientRect();
      const canvas = document.querySelector('#thief');
      const head = document.querySelector('.head');
      return {
        children: head.children.length, last: head.lastElementChild.id,
        W: canvas.width, H: canvas.height, canvas: r('#thief').toJSON(), head: r('.head').toJSON(),
        logo: r('.logo').toJSON(), stat: r('.stat').toJSON(),
        rows: [...document.querySelectorAll('.stat__item')].map((e) => e.getBoundingClientRect().top),
        clipped: [...document.querySelectorAll('.stat dd')].some((dd) => dd.classList.contains('is-clipped')),
        lh: parseFloat(getComputedStyle(document.querySelector('.stat')).lineHeight),
        ch: document.querySelector('.logo').getBoundingClientRect().width / 24,
        scroll: document.documentElement.scrollWidth, inner: window.innerWidth,
        pixelated: getComputedStyle(canvas).imageRendering,
      };
    }""")
    canvas, logo, stat = fit["canvas"], fit["logo"], fit["stat"]

    assert fit["children"] == 3 and fit["last"] == "thief"
    assert (fit["W"], fit["H"]) == (W, 48)
    assert (canvas["width"], canvas["height"]) == (W * 3, 144)
    assert fit["pixelated"] == "pixelated"
    assert canvas["right"] <= fit["head"]["right"] and fit["head"]["width"] - canvas["width"] < 3 + 2 * 8
    # Logo en las líneas 1-2 y los cuatro datos en las 3-6, con 2ch de margen a cada
    # lado dentro de las columnas 0-119 de la franja (la jamba está en la 120).
    text_right = canvas["x"] + 120 * 3 - 2 * fit["ch"]
    assert canvas["y"] <= logo["y"] and logo["bottom"] <= canvas["y"] + 2 * fit["lh"] + 0.5
    assert [round(top - canvas["y"]) for top in fit["rows"]] == [round(fit["lh"] * n) for n in (2, 3, 4, 5)]
    assert stat["bottom"] <= canvas["bottom"] + 0.5
    assert abs(logo["x"] - canvas["x"] - 2 * fit["ch"]) <= 1
    assert logo["right"] <= text_right and stat["right"] <= text_right + 0.5
    assert not fit["clipped"]
    assert fit["scroll"] <= fit["inner"]


def test_the_panoramic_strip_follows_the_window_width(open_view):
    page = open_view(viewport={"width": 1600, "height": 1000})
    sizes = []
    for width in (1400, 1040):
        sizes.append(page.evaluate("document.querySelector('#thief').width"))
        page.set_viewport_size({"width": width, "height": 1000})
        settle(page)
        page.wait_for_timeout(300)
    narrow = page.evaluate("[document.querySelector('#thief').width, document.querySelector('#thief').getBoundingClientRect().width]")

    assert sizes[0] > sizes[1] > narrow[0]
    assert narrow == [338, 1014]


def test_shift_f10_walks_the_done_menu_and_escape_returns_to_the_row(open_view):
    page = open_view()
    row = done_row(page)
    row.focus()

    page.keyboard.press("Shift+F10")
    assert page.evaluate("document.activeElement.id") == "row-menu-file"

    page.keyboard.press("ArrowDown")
    assert page.evaluate("document.activeElement.id") == "row-menu-folder"

    page.keyboard.press("Escape")

    assert page.is_hidden("#row-menu")
    assert page.evaluate("document.activeElement.dataset.index") == "0"


@pytest.mark.parametrize("viewport", [{"width": 1085, "height": 940}, {"width": 1040, "height": 844}])
def test_final_result_yields_to_three_table_and_three_log_lines(open_view, viewport):
    page = open_view(viewport=viewport)
    show_scene(page, "final-fallos")
    lh = line_px(page)
    table, log, _ = whole_lines(page)
    fit = page.evaluate("""() => {
      const log = document.querySelector('#p-log').getBoundingClientRect();
      const work = document.querySelector('#work').getBoundingClientRect();
      return {
        logBottom: log.bottom,
        workBottom: work.bottom,
        result: document.querySelector('#result').clientHeight,
      };
    }""")

    assert table // lh == 3
    assert log // lh == 3
    assert fit["logBottom"] <= fit["workBottom"] + 0.5
    assert fit["result"] % lh == 0


# --- revisión de los contratos de vista ---------------------------------------


def test_context_menu_only_opens_retry_options_on_failed_or_skipped_rows(open_view):
    page = open_view()
    apply(page, [state("running", "audio"), job(total=1), track(0, "fallida", error="DRM")])

    page.locator("#transfers tr").first.click(button="right")
    assert visible_row_menu(page) == [
        "Reintentar en Soulseek",
        "Reintentar en todas las fuentes",
        "Pegar enlace…",
    ]
    page.keyboard.press("Escape")

    apply(page, [track(0, "bajando", source="youtube", ext=".mp3", fraction=0.5)])
    prevented = page.evaluate("""() => {
      const row = document.querySelector('#transfers tr');
      const event = new MouseEvent('contextmenu', {bubbles: true, cancelable: true, clientX: 20, clientY: 20});
      row.dispatchEvent(event);
      return {prevented: event.defaultPrevented, open: document.querySelector('#row-menu').matches(':popover-open')};
    }""")

    assert prevented == {"prevented": False, "open": False}
    assert page.is_hidden("#row-menu")


@pytest.mark.parametrize("viewport", SPLIT_VIEWPORTS)
def test_the_leftover_under_the_log_is_less_than_one_line(open_view, viewport):
    page = open_view(viewport=viewport)
    show_scene(page, "album-en-vivo")
    leftover, lh = page.evaluate("""() => ({
      leftover: document.querySelector('#work').getBoundingClientRect().bottom
        - document.querySelector('#p-log').getBoundingClientRect().bottom,
      lh: parseFloat(getComputedStyle(document.querySelector('#log')).lineHeight),
    })""").values()

    assert 0 <= leftover <= lh - 1


def test_every_transfer_row_measures_exactly_one_line(open_view):
    page = open_view()
    show_scene(page, "album-en-vivo")
    heights = page.evaluate("[...document.querySelectorAll('#transfers tr')].map((tr) => tr.getBoundingClientRect().height)")
    lh = line_px(page)

    assert heights
    assert set(heights) == {lh}


def test_one_wheel_step_leaves_both_scrollers_on_a_whole_line(open_view):
    page = open_view(viewport={"width": 1040, "height": 844})
    show_scene(page, "album-en-vivo")
    apply(page, [log("10:00:00", "j", "info", f"Línea {n}.") for n in range(50)])
    lh = line_px(page)

    page.locator("#transfers-scroll").hover()
    page.mouse.wheel(0, 57)
    page.wait_for_function("(top) => document.querySelector('#transfers-scroll').scrollTop === top", arg=2 * lh)
    table_top = page.evaluate("document.querySelector('#transfers-scroll').scrollTop")

    page.evaluate("document.querySelector('#log-scroll').scrollTop = 0")
    page.locator("#log-scroll").hover()
    page.mouse.wheel(0, 57)
    page.wait_for_function("(top) => document.querySelector('#log-scroll').scrollTop === top", arg=2 * lh)
    log_top = page.evaluate("document.querySelector('#log-scroll').scrollTop")

    assert table_top % lh == 0
    assert log_top % lh == 0


def test_a_two_line_sources_row_keeps_the_log_lines(open_view):
    page = open_view(viewport={"width": 1085, "height": 940})
    show_scene(page, "album-en-vivo")
    page.evaluate("splitLines(4)")
    lh = line_px(page)

    apply(page, [source("youtube", "desactivada", reason="cuenta rechazada por una explicación bastante larga")])
    page.wait_for_timeout(SUMMARY_WAIT_MS)

    ladder_lines = page.evaluate("document.querySelector('#sum-ladder').getBoundingClientRect().height") / lh
    table, log, lh = whole_lines(page)
    assert ladder_lines == 2
    assert log // lh == 4
    assert table % lh == 0
    assert log % lh == 0


def test_result_scrolls_by_whole_lines_at_the_minimum_window(open_view):
    page = open_view(viewport={"width": 1040, "height": 844})
    show_scene(page, "final-fallos")
    lh = line_px(page)
    page.locator("#result").hover()
    page.mouse.wheel(0, 57)
    page.wait_for_function("(top) => document.querySelector('#result').scrollTop === top", arg=2 * lh)

    assert page.evaluate("document.querySelector('#result').scrollTop") % lh == 0


def test_result_has_its_ten_lines_at_1200x1180(open_view):
    page = open_view(viewport={"width": 1200, "height": 1180})
    show_scene(page, "final-fallos")
    fit = page.evaluate("""() => {
      const result = document.querySelector('#result');
      return {
        height: document.querySelector('#p-result').getBoundingClientRect().height,
        top: result.scrollTop,
        scrollHeight: result.scrollHeight,
        clientHeight: result.clientHeight,
      };
    }""")

    assert fit["height"] == 312
    assert fit["scrollHeight"] == fit["clientHeight"]


def test_row_menu_stays_inside_the_window_at_every_corner(open_view):
    page = open_view()
    done_row(page)
    boxes = page.evaluate("""() => {
      const menu = document.querySelector('#row-menu');
      const row = document.querySelector('#transfers tr');
      const corners = [[10, 10], [innerWidth - 10, 10], [10, innerHeight - 10], [innerWidth - 10, innerHeight - 10]];
      return corners.map(([x, y]) => {
        if (menu.matches(':popover-open')) menu.hidePopover();
        const event = new MouseEvent('contextmenu', {bubbles: true, cancelable: true, clientX: x, clientY: y});
        row.dispatchEvent(event);
        const box = menu.getBoundingClientRect();
        return {left: box.left, top: box.top, right: box.right, bottom: box.bottom, width: innerWidth, height: innerHeight};
      });
    }""")

    for box in boxes:
        assert box["left"] >= 0
        assert box["top"] >= 0
        assert box["right"] <= box["width"] + 0.5
        assert box["bottom"] <= box["height"] + 0.5


def test_the_row_menu_closes_when_the_row_changes_group(open_view):
    page = open_view()
    row = failed_row(page)
    row.click(button="right")
    assert page.is_visible("#row-menu")

    apply(page, [track(0, "buscando", source="soulseek")])

    assert page.is_hidden("#row-menu")


def test_split_aria_reports_the_real_lines_when_the_log_yields_below_three(open_view):
    page = open_view(viewport={"width": 1040, "height": 640})
    show_scene(page, "album-en-vivo")

    applied = int(page.get_attribute("#split", "aria-valuenow"))
    real = int(log_lines(page))

    assert applied == real
    assert applied < 3


def test_arrow_up_from_outside_the_buttons_goes_to_the_last_one(open_view):
    page = open_view()
    row = done_row(page)
    row.click(button="right")

    page.evaluate("""() => {
      document.activeElement.blur();
      document.querySelector('#row-menu').dispatchEvent(
        new KeyboardEvent('keydown', {key: 'ArrowUp', bubbles: true, cancelable: true})
      );
    }""")

    assert page.evaluate("document.activeElement.id") == "row-menu-folder"


LONG_REVIEW = {
    **REVIEW_DATA,
    "items": [
        {**review_item(29, "Dirty Sticky Floors - Lexicon Avenue Vocal Remix", "10:24", "dudosa",
                       [web_match("YouTube · Dave Gahan ◆ Dirty Sticky Floors (Lexicon Avenue Vocal Mix) [HD] — Lines Time Machine · 10:25 (+1 s)")]),
         "artist": "Dave Gahan, Lexicon Avenue"},
    ],
}


def test_review_long_option_stays_on_one_line_and_title_keeps_its_phase(open_view):
    page = open_view()
    apply(page, [dialog("review", LONG_REVIEW)])
    row = review_row(page, 29)
    geo = row.evaluate("""(node) => {
      const box = (s) => node.querySelector(s).getBoundingClientRect();
      const lh = parseFloat(getComputedStyle(node).lineHeight);
      const phase = node.querySelector('.review__title > :last-child');
      return {
        select: box('[data-role="option"]').height, lh,
        phaseRight: phase.getBoundingClientRect().right, phaseFull: phase.scrollWidth <= phase.clientWidth,
        act: box('.review__act').left,
      };
    }""")

    assert geo["select"] <= geo["lh"] + 1
    assert geo["phaseFull"] and geo["phaseRight"] <= geo["act"] + 0.5
    assert row.locator('[data-role="option"]').get_attribute("title").startswith("YouTube · Dave Gahan")


def test_summary_progress_columns_line_up_with_tracks_and_do_not_move(open_view):
    page = open_view()
    show_scene(page, "album-en-vivo")
    page.wait_for_timeout(SUMMARY_WAIT_MS)
    lefts = """() => {
      const left = (s) => Math.round(document.querySelector(s).getBoundingClientRect().left);
      return [left('#sum-done'), left('#sum-percent'), left('#sum-active'), left('#sum-bytes'), left('#sum-speed'), left('#sum-left')];
    }"""
    before = page.evaluate(lefts)
    page.evaluate("""() => {
      document.querySelector('#sum-percent').textContent = '100%';
      document.querySelector('#sum-bytes').textContent = '1234,5 MB';
      document.querySelector('#sum-speed').textContent = '0 B/s';
    }""")
    after = page.evaluate(lefts)

    assert before[0] == before[1] and before[2] == before[3]
    assert before == after


def test_sessions_button_counts_active_sites_and_logs_out(open_view):
    page = open_view(snapshot={
        "sessions": [
            {"key": "youtube", "label": "YouTube", "active": True},
            {"key": "x", "label": "X", "active": False},
        ]
    })

    assert "✓1" in text(page, "#btn-login")
    page.locator("#btn-login").click()
    assert "dentro" in page.locator(".sessions-menu__row").nth(0).inner_text()
    page.locator('#sessions-menu [data-logout="youtube"]').click()
    assert calls(page, "logout") == [["youtube"]]
    assert page.locator("#sessions-menu").is_hidden()


def test_sessions_button_stays_reachable_after_a_finished_video(open_view):
    page = open_view(snapshot={"sessions": [{"key": "x", "label": "X", "active": False}]})
    apply(page, [video_job(), state("running", "video")])
    apply(page, [state("finished", "video")])

    assert page.locator("#btn-login").is_visible()
    page.keyboard.press("Alt+s")
    page.locator('#sessions-menu [data-login="x"]').click()
    assert calls(page, "login") == [["x"]]


def test_sessions_menu_starts_the_login_of_the_chosen_site(open_view):
    page = open_view(snapshot={
        "sessions": [
            {"key": "youtube", "label": "YouTube", "active": False},
            {"key": "x", "label": "X", "active": True},
        ]
    })

    page.locator("#btn-login").click()
    page.locator('#sessions-menu [data-login="youtube"]').click()

    assert calls(page, "login") == [["youtube"]]


def test_login_required_summary_offers_the_login_button(open_view):
    page = open_view(snapshot={
        "sessions": [{"key": "youtube", "label": "YouTube", "active": False}]
    })
    apply(page, [{"type": "summary", "kind": "video", "title": "x", "done": 0,
                  "total": 0, "failed": [], "format": "", "folder": "", "elapsed": 0,
                  "text": "pide iniciar sesión", "action": "login", "login": "youtube"}])

    page.locator("#btn-login-result").click()

    assert calls(page, "login") == [["youtube"]]


def test_login_required_on_unknown_host_shows_no_button(open_view):
    page = open_view(snapshot={
        "sessions": [{"key": "youtube", "label": "YouTube", "active": False}]
    })
    apply(page, [{"type": "summary", "kind": "video", "title": "x", "done": 0,
                  "total": 0, "failed": [], "format": "", "folder": "", "elapsed": 0,
                  "text": "pide iniciar sesión", "action": "login", "login": "ejemplo.com"}])

    assert "pide iniciar sesión" in text(page, "#result")
    assert page.locator("#btn-login-result").count() == 0


# --- Ficha final, historial, aviso, errores, cola y atajos -----------------


def media_file(index=0, name=None, size=48_200_000, width=1920, height=1080,
               duration=225.4, video_codec="h264", audio_codec="aac"):
    return {
        "index": index, "name": name or f"vídeo-{index + 1}.mp4", "size": size,
        "width": width, "height": height, "duration": duration,
        "video_codec": video_codec, "audio_codec": audio_codec,
    }


def media_summary(count=1, **over):
    files = [media_file(i) for i in range(count)]
    data = dict(
        type="summary", kind="video", title="Sasha - Airdrawndagger (Full Album)",
        done=count, total=count, failed=[], format="", folder=r"D:\Vídeos\joseante",
        elapsed=123, text="terminado", hint="", action="", detail="", login="", files=files,
    )
    data.update(over)
    return data


def failure_summary(**over):
    data = dict(
        type="summary", kind="video", title="Sasha - Airdrawndagger", done=0, total=1,
        failed=[], format="", folder="", elapsed=3, text="la web ha cambiado",
        hint="Actualiza yt-dlp y se reintenta solo.",
        action="update", detail="ERROR: unable to extract player response", login="", files=[],
    )
    data.update(over)
    return data


def history_entry(index=0, **over):
    data = dict(
        index=index, date="2026-12-04T11:47", title="Sasha — Airdrawndagger", url="https://open.spotify.com/album/x",
        kind="music", folder=r"D:\Música\joseante\Sasha", count=16, exists=True,
    )
    data.update(over)
    return data


def assert_facts_do_not_overlap(page):
    rects = page.evaluate("""() => {
        return [...document.querySelectorAll('#result .result__facts dt')].map((dt) => {
            const label = dt.getBoundingClientRect();
            const value = dt.nextElementSibling.getBoundingClientRect();
            return { top: label.top, right: label.right, left: label.left, valueLeft: value.left, valueTop: value.top };
        });
    }""")
    assert len({round(row["top"], 1) for row in rects}) == len(rects)
    assert all(row["right"] < row["valueLeft"] for row in rects)
    assert all(abs(row["top"] - row["valueTop"]) < 0.5 for row in rects)


def test_video_result_shows_media_facts_and_opens_the_file(open_view):
    page = open_view()
    apply(page, [state("finished", "video", [], 123), media_summary()])
    settle(page)
    assert_facts_do_not_overlap(page)

    result = text(page, "#result")
    assert "Sasha - Airdrawndagger" in result
    assert "1920×1080" in result and "1080p" in result
    assert "H.264 + AAC" in result
    assert "3:45" in result
    assert "48,2 MB" in result
    assert r"D:\Vídeos\joseante" in result
    assert "abrir fichero" in text(page, "#keys")
    assert text(page, "#btn-open-file") == "Abrir fichero"

    page.click("#btn-open-file")
    page.keyboard.press("Alt+f")
    page.click("#btn-open-result")

    assert calls(page, "open_result_file") == [[0], [0]]
    assert calls(page, "open_folder") == [[]]


def test_video_result_with_several_files_lists_each_and_opens_by_row(open_view):
    page = open_view()
    apply(page, [state("finished", "video", [], 123), media_summary(5)])
    settle(page)
    assert_facts_do_not_overlap(page)

    rows = page.locator(".result__file")
    assert rows.count() == 5
    first = rows.first.inner_text()
    assert "vídeo-1.mp4" in first and "1080p" in first and "3:45" in first and "48,2 MB" in first
    facts = text(page, "#result")
    assert "5 ficheros" in facts and "241,0 MB" in facts

    rows.nth(1).dblclick()
    rows.nth(2).focus()
    page.keyboard.press("Enter")
    page.click("#btn-open-file")

    assert calls(page, "open_result_file") == [[1], [2], [0]]


def test_video_result_leaves_out_fields_without_data(open_view):
    page = open_view()
    file = media_file(size=0, width=0, height=0, duration=0, video_codec="", audio_codec="opus")
    apply(page, [state("finished", "video", [], 10), media_summary(1, files=[file], folder="")])
    settle(page)

    labels = page.locator(".result__facts dt").all_inner_texts()
    assert labels == ["título", "códec", "tiempo"]
    facts = text(page, "#result")
    assert "Opus" in facts
    assert "resolución" not in facts and "duración" not in facts and "tamaño" not in facts


@pytest.mark.parametrize("case", ["one", "many", "failure"])
def test_video_result_fits_at_the_minimum_height(open_view, case):
    page = open_view(viewport={"width": 1040, "height": 883})
    if case == "failure":
        apply(page, [state("failed", "video", [], 3), failure_summary()])
    else:
        apply(page, [state("finished", "video", [], 123), media_summary(1 if case == "one" else 5)])
    settle(page)

    fits = page.evaluate("""() => {
        const panel = document.querySelector('#p-result').getBoundingClientRect();
        const result = document.querySelector('#result');
        const keys = document.querySelector('#keys').getBoundingClientRect();
        return {
            page: document.documentElement.scrollHeight <= innerHeight,
            result: result.scrollHeight <= result.clientHeight,
            bottom: panel.bottom,
            keys: keys.top,
            scrollHeight: result.scrollHeight,
            clientHeight: result.clientHeight,
            panelHeight: panel.height,
        };
    }""")
    assert fits["page"]
    assert fits["result"], (fits["scrollHeight"], fits["clientHeight"], fits["bottom"], fits["keys"], fits["panelHeight"])
    assert fits["bottom"] <= fits["keys"] + 0.5


def test_failed_summary_shows_hint_detail_and_updates_tools_once(open_view):
    page = open_view()
    apply(page, [state("failed", "video", [], 3), failure_summary()])
    settle(page)

    assert "la web ha cambiado" in text(page, "#result")
    assert "Actualiza yt-dlp y se reintenta solo." in text(page, "#result")
    detail = page.locator(".result__detail")
    assert detail.inner_text() == "ERROR: unable to extract player response"
    assert detail.get_attribute("title") == "ERROR: unable to extract player response"
    assert "result__state--failed" in page.get_attribute(".result__state", "class")

    page.click("#btn-update-result")

    assert calls(page, "update_tools") == [[]]
    assert page.is_disabled("#btn-update-result")


def test_failed_summary_retries_or_offers_no_action(open_view):
    page = open_view()
    apply(page, [state("failed", "video", [], 3), failure_summary(action="retry", text="sin conexión")])
    settle(page)
    page.click("#btn-retry-result")
    assert calls(page, "retry_failed") == [[]]

    apply(page, [failure_summary(action="", text="ya no existe", hint="El vídeo se borró.")])
    settle(page)
    assert page.locator("#btn-update-result").count() == 0
    assert page.locator("#btn-retry-result").count() == 0


def test_album_with_zero_done_and_failed_tracks_is_not_painted_as_a_failure(open_view):
    page = open_view()
    failed = [dict(number=1, title="Drempels", phase="fallida", source="soulseek", reason="DRM")]
    summary_event = summary("Sasha — Airdrawndagger (2002)", 0, 2, failed, "2 MP3", 9, r"D:\Música\Airdrawndagger")
    summary_event.update(action="retry", hint="Comprueba la conexión.", detail="ERROR de prueba")
    apply(page, [state("finished", "audio", [], 9), summary_event])
    settle(page)

    assert "Faltan 1 pista" in text(page, "#result")
    assert page.locator(".result__state--failed").count() == 0
    assert page.locator("#btn-retry-result").count() == 0


def test_failure_detail_clips_with_points_and_keeps_the_whole_text(open_view):
    page = open_view(viewport={"width": 1040, "height": 940})
    detail = "ERROR: " + "x" * 300
    apply(page, [state("failed", "video", [], 3), failure_summary(detail=detail)])
    settle(page)

    fits = page.evaluate("""() => {
        const node = document.querySelector('.result__detail');
        return {
            clipped: node.scrollWidth > node.clientWidth,
            overflow: getComputedStyle(node).textOverflow,
            title: node.title,
        };
    }""")
    assert fits["clipped"]
    assert fits["overflow"] == "ellipsis"
    assert fits["title"] == detail


def test_failed_login_summary_keeps_the_login_button(open_view):
    page = open_view()
    page.evaluate("window.__returns.history = { ok: true, entries: [] }")

    apply(page, [state("failed", "video", [], 3), failure_summary(
        action="login", login="youtube", text="pide iniciar sesión",
        hint="Inicia sesión en la web con el botón.", detail="Sign in to confirm you are not a bot",
    )])
    settle(page)

    assert "Inicia sesión en la web con el botón." in text(page, "#result")
    page.click("#btn-login-result")
    assert calls(page, "login") == [["youtube"]]


def test_history_dialog_lists_entries_and_opens_a_file(open_view):
    page = open_view()
    page.evaluate("(entries) => { window.__returns.history = { ok: true, entries }; }", [
        history_entry(0),
        history_entry(1, title="", url="https://www.youtube.com/watch?v=x", kind="video", exists=False),
    ])

    page.keyboard.press("Alt+h")
    page.wait_for_selector("#dlg-history[open] .history__row")
    rows = page.locator(".history__row")
    assert rows.count() == 2
    assert "4 dic 11:47" in rows.first.inner_text()
    assert "música" in rows.first.inner_text()
    assert "https://www.youtube.com/watch?v=x" in rows.nth(1).inner_text()
    assert page.is_disabled('.history__row[data-index="1"] [data-open="1"]')

    page.click('.history__row[data-index="0"] [data-open="0"]')
    assert calls(page, "open_history") == [[0]]

    page.click("#btn-history-close")
    assert page.is_hidden("#dlg-history")


def test_history_rewind_fills_the_url_and_switches_tab(open_view):
    page = open_view()
    entries = [
        history_entry(0, kind="music", url="https://open.spotify.com/album/x"),
        history_entry(1, kind="video", url="https://www.youtube.com/watch?v=x", title="Un vídeo"),
    ]
    page.evaluate("(entries) => { window.__returns.history = { ok: true, entries }; }", entries)

    page.click("#btn-history")
    page.wait_for_selector("#dlg-history[open] .history__row")
    page.click('.history__row[data-index="0"] [data-again="0"]')

    assert page.input_value("#url") == "https://open.spotify.com/album/x"
    assert page.get_attribute("body", "data-tab") == "audio"
    assert page.is_hidden("#dlg-history")
    assert page.evaluate("document.activeElement.id") == "btn-go"
    assert calls(page, "set_url") == [["https://open.spotify.com/album/x"]]
    assert calls(page, "submit") == []

    page.click("#btn-history")
    page.wait_for_selector("#dlg-history[open] .history__row")
    page.click('.history__row[data-index="1"] [data-again="1"]')

    assert page.input_value("#url") == "https://www.youtube.com/watch?v=x"
    assert page.get_attribute("body", "data-tab") == "video"


def test_empty_history_says_so_and_escape_closes_it(open_view):
    page = open_view()
    page.evaluate("window.__returns.history = { ok: true, entries: [] }")

    page.click("#btn-history")
    page.wait_for_selector("#dlg-history[open]")
    assert "Aún no has bajado nada." in text(page, "#history-list")

    page.keyboard.press("Escape")
    assert page.is_hidden("#dlg-history")


def test_detection_line_warns_about_a_link_already_downloaded(open_view):
    page = open_view()
    url = "https://www.youtube.com/watch?v=abc"
    page.fill("#url", url)
    apply(page, [link(url, site="YouTube", title="Un vídeo", count=1, seen={
        "index": 0, "date": "2026-12-04T11:47", "title": "Sasha — Airdrawndagger",
    })])
    settle(page)

    seen = page.locator("#detect-seen")
    assert seen.is_visible()
    assert "ya lo bajaste el 4 dic" in seen.inner_text()
    assert "Sasha — Airdrawndagger" in seen.get_attribute("title")
    assert "2026-12-04T11:47" in seen.get_attribute("title")
    assert calls(page, "submit") == []


def test_notification_option_sits_between_sound_and_close_and_is_saved(open_view):
    page = open_view()
    labels = page.evaluate("[...document.querySelectorAll('#dest-full .check')].map((c) => c.textContent.trim())")
    assert labels == ["Sonido", "Aviso", "Cerrar"]

    page.uncheck("#done-notify")
    page.check("#done-notify")
    assert calls(page, "set_option")[-1] == ["notify_when_done", True]

    saved = len(calls(page, "set_option"))
    apply(page, [option("notify_when_done", False)])
    assert not page.is_checked("#done-notify")
    assert len(calls(page, "set_option")) == saved


def test_queue_context_menu_removes_and_copies_the_link(open_view):
    page = open_view()
    apply(page, [state("idle", "video", [QUEUE_YT, QUEUE_BC])])

    page.locator(".queue__item").first.click(button="right")
    assert page.is_visible("#queue-menu")
    page.click("#queue-menu-remove")
    assert calls(page, "remove_queued") == [[0]]
    assert page.is_hidden("#queue-menu")

    page.evaluate("""() => {
        Object.defineProperty(navigator, "clipboard", {
            configurable: true,
            value: { writeText: async (text) => { window.__copied = text; } },
        });
    }""")
    page.locator(".queue__item").nth(1).click(button="right")
    page.click("#queue-menu-copy")
    page.wait_for_function("window.__copied !== undefined")

    assert page.evaluate("window.__copied") == QUEUE_BC["url"]
    assert page.is_hidden("#queue-menu")


def tab_to_queue(page):
    for _ in range(60):
        if page.evaluate("""() => {
            const active = document.activeElement;
            return active.id === 'queue' || active.classList.contains('queue__item');
        }"""):
            return
        page.keyboard.press("Tab")
    raise AssertionError("Tab no llegó a la cola")


def test_queue_keyboard_walks_the_rows_and_removes_the_active_one(open_view):
    page = open_view()
    apply(page, [state("idle", "video", [QUEUE_YT, QUEUE_BC, QUEUE_SP])])

    tab_to_queue(page)
    assert all(word in text(page, "#keys") for word in ("quitar", "opciones", "moverse"))

    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    assert page.evaluate("[...document.querySelectorAll('#queue .queue__item')].map((i) => i.tabIndex)") == [-1, 0, -1]
    assert page.evaluate("document.activeElement.dataset.index") == "1"

    page.keyboard.press("Shift+F10")
    assert page.is_visible("#queue-menu")
    assert page.evaluate("document.activeElement.id") == "queue-menu-remove"
    page.keyboard.press("Enter")
    assert calls(page, "remove_queued") == [[1]]
    assert page.is_hidden("#queue-menu")
    assert page.evaluate("document.activeElement.dataset.index") == "1"

    page.keyboard.press("Delete")
    assert calls(page, "remove_queued") == [[1], [1]]


def test_ctrl_3_focuses_the_folder_with_history_in_the_bar(open_view):
    page = open_view()

    page.keyboard.press("Control+3")

    assert page.evaluate("document.activeElement.id") == "folder"
    assert page.get_attribute("#btn-history", "tabindex") is None


def test_shortcut_bar_follows_the_moment_with_at_most_four_groups(open_view):
    page = open_view()

    def groups():
        return page.locator("#keys .keys__group span").count()

    assert groups() == 4
    idle = text(page, "#keys")
    assert all(word in idle for word in ("descargar", "pegar", "pestaña", "historial"))

    apply(page, [state("running", "video")])
    running = text(page, "#keys")
    assert all(word in running for word in ("añadir a la cola", "cancelar", "transferencias", "bitácora"))

    apply(page, [state("finished", "video", [], 10), failure_summary(action="")])
    folder = text(page, "#keys")
    assert "abrir carpeta" in folder and "historial" in folder

    apply(page, [state("finished", "video", [], 10), media_summary()])
    file = text(page, "#keys")
    assert "abrir fichero" in file and "historial" in file

    table = text(page, "#keytable")
    assert all(key in table for key in ("alt+h", "alt+f", "supr"))


def test_video_card_shows_the_job_link(open_view):
    page = open_view()
    url = "https://x.com/someone/status/123"
    apply(page, [{**video_job(), "url": url}, state("running", "video")])

    facts = text(page, "#video-facts")
    assert url in facts and "—" not in facts.split("enlace", 1)[1].split("guarda en", 1)[0]
