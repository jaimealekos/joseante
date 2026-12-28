"""Pruebas de la escena del ladrón: director, sprites, pintado e integración.

Cargan los ficheros de assets/ui en páginas sin red y llaman a sus globales
desde page.evaluate, como el resto de pruebas de la vista.
"""

import json
from pathlib import Path

import pytest

playwright_api = pytest.importorskip("playwright.sync_api")

REPO = Path(__file__).resolve().parent.parent
UI = REPO / "assets" / "ui"
DIRECTOR = UI / "ladron-director.js"
PERSONAJE = UI / "ladron-personaje.js"
ATREZO = UI / "ladron-atrezo.js"
ESCENA = UI / "ladron-escena.js"
INDEX_URL = (UI / "index.html").as_uri()

REPOSO_VARIATIONS = ["bostezar", "dormitar", "soplar_vinilo", "mirar_reloj", "silbar", "polilla"]
LANES = {"soulseek": "off", "youtube": "off", "soundcloud": "off", "bandcamp": "off"}
SEARCHING = {**LANES, "soulseek": "searching"}


def signal(now=0, **overrides):
    """Señales completas del contrato, con lo que cambia cada paso encima."""
    values = {
        "now": now,
        "jobState": "idle",
        "kind": None,
        "dialog": None,
        "queueSize": 0,
        "total": 0,
        "phases": {},
        "lanes": dict(LANES),
        "speed": 0,
        "queuePlace": None,
        "downloadingSource": None,
        "format": "flac",
        "done": 0,
        "failed": 0,
        "sure": 0,
        "warnings": 0,
        "allFlac": False,
        "doneSound": False,
        "queueDialogAuto": False,
        "alternativeTaken": False,
        "alternative": False,
    }
    values.update(overrides)
    return values


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as driver:
        engine = driver.chromium.launch(channel="msedge", headless=True)
        yield engine
        engine.close()


@pytest.fixture
def page(browser):
    current = browser.new_page()
    current.add_script_tag(path=str(DIRECTOR))
    yield current
    current.close()


def create(page, durations=None, randoms=None):
    page.evaluate(
        """({durations, randoms}) => {
            window.__randoms = randoms || [];
            window.__randomIndex = 0;
            window.director = LadronDirector.create({
                durations: durations || {},
                random: () => {
                    if (window.__randoms.length === 0) return 0;
                    const index = Math.min(window.__randomIndex, window.__randoms.length - 1);
                    window.__randomIndex += 1;
                    return window.__randoms[index];
                },
            });
        }""",
        {"durations": durations or {}, "randoms": randoms or []},
    )


def update(page, values):
    return page.evaluate("(signals) => window.director.update(signals)", values)


def click(page, now):
    page.evaluate("(now) => window.director.click(now)", now)


SCENES = [
    ("reposo", [{"now": 0}], "reposo"),
    ("leyendo", [{"now": 0, "jobState": "running", "phases": {"encontrada": 4}}], "leyendo"),
    ("error_gana_a_dialogo", [{"now": 0, "jobState": "failed", "dialog": "review"}], "error"),
    ("cancelado_gana_a_dialogo", [{"now": 0, "jobState": "cancelled", "dialog": "album"}], "cancelado"),
    ("revisar", [{"now": 0, "jobState": "running", "dialog": "review"}], "revisar"),
    ("esperando_usuario", [{"now": 0, "jobState": "running", "dialog": "queue"}], "esperando_usuario"),
    ("fin_gana_a_espera", [
        {"now": 0},
        {"now": 1000, "jobState": "finished"},
    ], "terminado"),
    ("dialogo_gana_a_fin", [
        {"now": 0},
        {"now": 1000, "jobState": "finished"},
        {"now": 1500, "jobState": "finished", "dialog": "review"},
    ], "revisar"),
    ("fin_pasa_a_reposo", [
        {"now": 0},
        {"now": 1000, "jobState": "finished"},
        {"now": 9000, "jobState": "finished"},
    ], "reposo"),
    ("convirtiendo", [{"now": 0, "jobState": "running", "phases": {"convirtiendo": 1}}], "convirtiendo"),
    ("etiquetando", [{"now": 0, "jobState": "running", "phases": {"etiquetando": 1}}], "etiquetando"),
    ("buscando_gana_a_convirtiendo", [
        {"now": 0, "jobState": "running", "phases": {"convirtiendo": 1, "buscando": 1}, "lanes": dict(SEARCHING)},
    ], "buscando"),
    ("abriendo_y_bajando", [
        {"now": 0, "jobState": "running"},
        {"now": 1000, "jobState": "running", "phases": {"bajando": 1}},
        {"now": 4000, "jobState": "running", "phases": {"bajando": 1}},
    ], "bajando"),
    ("bajando_gana_a_convirtiendo", [
        {"now": 0, "jobState": "running"},
        {"now": 1000, "jobState": "running", "phases": {"bajando": 1}},
        {"now": 4000, "jobState": "running", "phases": {"bajando": 1, "convirtiendo": 1}},
    ], "bajando"),
    ("turno_gana_a_convirtiendo", [
        {"now": 0, "jobState": "running", "phases": {"convirtiendo": 1, "en-cola": 1}, "queuePlace": 4},
    ], "turno_soulseek"),
    ("turno_gana_a_buscando", [
        {"now": 0, "jobState": "running", "phases": {"en-cola": 1, "buscando": 1}, "queuePlace": 7, "lanes": dict(SEARCHING)},
    ], "turno_soulseek"),
    ("turno_soulseek", [{"now": 0, "jobState": "running", "phases": {"en-cola": 1}, "queuePlace": 7}], "turno_soulseek"),
    ("buscando", [{"now": 0, "jobState": "running", "phases": {"buscando": 1}, "lanes": dict(SEARCHING)}], "buscando"),
    ("buscando_gana_a_leyendo", [{"now": 0, "jobState": "running", "phases": {"buscando": 1}}], "buscando"),
]


@pytest.mark.parametrize(("name", "steps", "expected"), SCENES, ids=[case[0] for case in SCENES])
def test_priority_table_chooses_the_highest_scene(page, name, steps, expected):
    create(page)
    frame = None
    for step in steps:
        frame = update(page, signal(**step))

    assert frame["scene"] == expected


def test_turn_lasts_while_the_queued_track_leaves_for_another_source(page):
    create(page)
    queued = {"jobState": "running", "phases": {"en-cola": 1}, "queuePlace": 3}
    assert update(page, signal(0, **queued))["scene"] == "turno_soulseek"
    left = {"jobState": "running", "phases": {"encontrada": 1}}
    frame = update(page, signal(500, alternativeTaken=True, **left))
    assert frame["scene"] == "turno_soulseek"
    assert frame["params"]["alternativeTaken"] is True
    assert update(page, signal(3500, alternativeTaken=False, **left))["scene"] == "leyendo"


def test_alternative_taken_does_not_start_a_turn(page):
    create(page)
    frame = update(page, signal(0, jobState="running", phases={"encontrada": 1}, alternativeTaken=True))
    assert frame["scene"] == "leyendo"


def test_cancelado_plays_once_and_goes_back_to_rest(page):
    create(page)
    update(page, signal(0, jobState="running", phases={"bajando": 1}))
    assert update(page, signal(1000, jobState="cancelled"))["scene"] == "cancelado"
    assert update(page, signal(5999, jobState="cancelled"))["scene"] == "cancelado"
    assert update(page, signal(6000, jobState="cancelled"))["scene"] == "reposo"
    assert update(page, signal(60000, jobState="cancelled"))["scene"] == "reposo"


def test_error_lasts_ten_seconds_then_rest(page):
    create(page)
    update(page, signal(0, jobState="running"))
    assert update(page, signal(1000, jobState="failed"))["scene"] == "error"
    assert update(page, signal(10999, jobState="failed"))["scene"] == "error"
    assert update(page, signal(11000, jobState="failed"))["scene"] == "reposo"


def test_cancel_after_rest_starts_its_own_count(page):
    create(page)
    update(page, signal(0, jobState="cancelled"))
    update(page, signal(9000, jobState="cancelled"))
    update(page, signal(10000, jobState="running"))
    assert update(page, signal(20000, jobState="cancelled"))["scene"] == "cancelado"


def test_retry_without_main_job_shows_the_work(page):
    create(page)
    update(page, signal(0, jobState="finished"))
    update(page, signal(9000, jobState="finished"))
    frame = update(page, signal(9500, jobState="finished", retrying=True, phases={"conectando": 1}, queuePlace=None,
                                lanes=dict(SEARCHING)))
    assert frame["scene"] == "buscando"
    assert update(page, signal(9600, jobState="finished", phases={"lista": 1}))["scene"] == "reposo"


def test_each_job_of_the_queue_arrives(page):
    create(page)
    update(page, signal(0, jobState="running"))
    update(page, signal(1000, jobState="finished"))
    assert update(page, signal(1500, jobState="running"))["scene"] == "llega"
    update(page, signal(4000, jobState="cancelled"))
    assert update(page, signal(4500, jobState="running"))["scene"] == "llega"


def test_llega_lasts_two_seconds(page):
    create(page)
    assert update(page, signal(0))["scene"] == "reposo"
    assert update(page, signal(1000, jobState="running"))["scene"] == "llega"
    assert update(page, signal(2999, jobState="running"))["scene"] == "llega"
    assert update(page, signal(3000, jobState="running"))["scene"] == "leyendo"


def test_error_interrupts_llega(page):
    create(page)
    update(page, signal(0))
    assert update(page, signal(1000, jobState="running"))["scene"] == "llega"
    assert update(page, signal(1500, jobState="failed"))["scene"] == "error"


def test_abriendo_happens_once_per_job(page):
    create(page)
    assert update(page, signal(0, jobState="running"))["scene"] == "leyendo"
    assert update(page, signal(1000, jobState="running", phases={"bajando": 1}))["scene"] == "abriendo"
    assert update(page, signal(3999, jobState="running", phases={"bajando": 1, "lista": 2}, done=2))["scene"] == "abriendo"
    assert update(page, signal(4000, jobState="running", phases={"bajando": 1, "lista": 2}, done=2))["scene"] == "bajando"
    assert update(page, signal(4200, jobState="running", phases={"lista": 3}, done=3))["scene"] == "leyendo"
    assert update(page, signal(4500, jobState="running", phases={"bajando": 1, "lista": 3}, done=3))["scene"] == "bajando"
    assert update(page, signal(5000, jobState="running", phases={"bajando": 1}))["scene"] == "abriendo"


def test_terminado_lasts_eight_seconds_then_reposo(page):
    create(page)
    update(page, signal(0))
    assert update(page, signal(1000, jobState="finished"))["scene"] == "terminado"
    assert update(page, signal(8999, jobState="finished"))["scene"] == "terminado"
    assert update(page, signal(9000, jobState="finished"))["scene"] == "reposo"


def test_dormido_after_ten_minutes_in_reposo(page):
    create(page)
    assert update(page, signal(0))["scene"] == "reposo"
    assert update(page, signal(599999))["scene"] == "reposo"
    assert update(page, signal(600000))["scene"] == "dormido"


def reposo_durations(duration_ms=1000):
    return {f"reposo:{name}": duration_ms for name in REPOSO_VARIATIONS}


def test_variations_every_six_to_fifteen_seconds_without_repeating(page):
    create(page, durations=reposo_durations(), randoms=[0])
    names = page.evaluate("LadronDirector.VARIATIONS.reposo.variations.map((v) => v.name)")
    assert names == REPOSO_VARIATIONS

    assert update(page, signal(0))["variation"] == "base"
    assert update(page, signal(5999))["variation"] == "base"

    seen = []
    now = 6000
    for _ in range(5):
        frame = update(page, signal(now))
        assert frame["variation"] != "base"
        assert frame["variation"] in REPOSO_VARIATIONS
        if seen:
            assert frame["variation"] != seen[-1]
        seen.append(frame["variation"])

        assert update(page, signal(now + 999))["variation"] == seen[-1]
        assert update(page, signal(now + 1000))["variation"] == "base"
        now += 1000 + 6000

    assert len(set(seen)) > 1


def test_variation_waits_at_most_fifteen_seconds(page):
    create(page, durations=reposo_durations(), randoms=[0.999999])
    assert update(page, signal(0))["variation"] == "base"
    assert update(page, signal(14999))["variation"] == "base"
    assert update(page, signal(15000))["variation"] != "base"


def test_failed_track_shrugs_only_when_it_has_another_source(page):
    create(page, durations={"gesture:encoger": 1000, "gesture:vinilo_roto": 1000})
    update(page, signal(0, jobState="running", total=2))
    assert update(page, signal(200, jobState="running", total=2, failed=1, alternative=True))["gesture"] == "encoger"
    update(page, signal(1300, jobState="running", total=2, failed=1))
    assert update(page, signal(1400, jobState="running", total=2, failed=2, alternative=False))["gesture"] == "vinilo_roto"


def test_second_gesture_is_discarded_without_queue(page):
    create(page, durations={"gesture:pulgar": 800})
    update(page, signal(0, jobState="running", sure=0))
    assert update(page, signal(100, jobState="running", sure=1))["gesture"] == "pulgar"
    assert update(page, signal(300, jobState="running", sure=2))["gesture"] == "pulgar"
    assert update(page, signal(899, jobState="running", sure=2))["gesture"] == "pulgar"
    assert update(page, signal(900, jobState="running", sure=2))["gesture"] is None
    assert update(page, signal(901, jobState="running", sure=2))["gesture"] is None
    assert update(page, signal(1000, jobState="running", sure=3))["gesture"] == "pulgar"


def test_click_gesture_is_discarded_while_another_lasts(page):
    create(page, durations={"gesture:pulgar": 800, "gesture:saludo": 600})
    update(page, signal(0, jobState="running", sure=0))
    update(page, signal(100, jobState="running", sure=1))
    click(page, 300)
    assert update(page, signal(300, jobState="running", sure=1))["gesture"] == "pulgar"
    assert update(page, signal(900, jobState="running", sure=1))["gesture"] is None
    click(page, 1000)
    assert update(page, signal(1000, jobState="running", sure=1))["gesture"] == "saludo"


def test_scene_change_waits_for_a_gesture_with_one_second_left(page):
    create(page, durations={"gesture:pulgar": 2000})
    update(page, signal(0, jobState="running"))
    assert update(page, signal(100, jobState="running", sure=1))["gesture"] == "pulgar"

    frame = update(page, signal(1200, jobState="running", phases={"bajando": 1}))
    assert frame["scene"] == "leyendo"
    assert frame["gesture"] == "pulgar"

    frame = update(page, signal(2099, jobState="running", phases={"bajando": 1}))
    assert frame["scene"] == "leyendo"

    frame = update(page, signal(2100, jobState="running", phases={"bajando": 1}))
    assert frame["scene"] == "abriendo"
    assert frame["gesture"] is None


def test_scene_change_cuts_a_gesture_with_more_than_one_second_left(page):
    create(page, durations={"gesture:pulgar": 3000})
    update(page, signal(0, jobState="running"))
    update(page, signal(100, jobState="running", sure=1))
    frame = update(page, signal(1200, jobState="running", phases={"bajando": 1}))

    assert frame["scene"] == "abriendo"
    assert frame["gesture"] is None


# --- Sprites, escena e integración (pruebas 6, 7 y 8 del contrato) ---

PERSONAJE_NAMES = [
    "quieto", "andar", "puntillas", "correr", "correr_sin_gorro", "gorro_suelo",
    "limar", "bostezar", "sentado_dormitar", "dormido", "soplar_vinilo", "mirar_reloj",
    "silbar", "seguir_polilla", "despertar", "frotar_manos", "recoger_plano",
    "clavar_nota", "estudiar_plano", "rascar_cabeza", "contar_dedos", "marcar_tiza",
    "pie_impaciente", "senalar", "encoger_hombros", "dos_vinilos", "estetoscopio",
    "ganzua", "chuleta", "oreja", "secar_sudor", "pulgar", "asomar", "llevar_vinilo",
    "llevar_pila", "meter_saco", "mirar_portada", "resbalar_atrapar", "esconderse",
    "taburete", "levantarse_un_poco", "periodico", "solitario", "mirar_techo",
    "mirar_usuario_cola", "prensa", "pegatina", "moviola", "vinilo_roto", "tirar_hombro",
    "patada", "cojear", "estatua", "escondido_alarma", "soltar", "sacudir_manos",
    "cargar_saco", "reverencia", "fruncir_contar", "saltar", "saludo_gorro",
]
ATREZO_NAMES = [
    "caja.cerrada", "caja.entornada", "caja.abierta", "caja.interior",
    "piloto.apagado", "piloto.encendido", "piloto.carril.apagado", "piloto.carril.encendido",
    "sirena.fija", "vinilo.canto", "vinilo.estante_fondo", "escalera", "cajon",
    "caja_carton", "ventanilla", "vinilo.mano", "plano.enrollado", "plano.abierto",
    "plano.largo", "caja_herramientas", "taburete", "prensa", "moviola", "numerito",
    "saco.oro", "lampara.tenue", "ventana.dia", "ventana.atardecer", "ventana.noche",
    "clavo", "nota", "interrogacion", "vigilante_luz",
]
ATREZO_ANIMATED = [
    "rueda", "sirena", "chispa", "lineas_chirrido", "vinilo.roto", "anicos",
    "humo", "saco", "lata", "estrellita", "lampara",
]


def test_every_sprite_follows_the_contract(browser):
    page = browser.new_page()
    page.add_script_tag(path=str(PERSONAJE))
    page.add_script_tag(path=str(ATREZO))
    problems = page.evaluate(
        """({personajeNames, atrezoNames, atrezoAnimated}) => {
            const problems = [];
            const files = [
                ['personaje', LadronPersonaje],
                ['atrezo', LadronAtrezo],
            ];
            for (const [label, data] of files) {
                const allowed = new Set(Object.keys(data.palette));
                for (const [name, sprite] of Object.entries(data.sprites)) {
                    if (!Array.isArray(sprite.rows) || sprite.rows.length !== sprite.h) {
                        problems.push(`${label} ${name}: filas ${sprite.rows?.length} != h ${sprite.h}`);
                        continue;
                    }
                    for (const row of sprite.rows) {
                        if (row.length !== sprite.w) problems.push(`${label} ${name}: fila de ${row.length} != w ${sprite.w}`);
                        for (const char of row) if (!allowed.has(char)) problems.push(`${label} ${name}: carácter ${char}`);
                    }
                    if (!(sprite.ax >= 0 && sprite.ax < sprite.w)) problems.push(`${label} ${name}: ax ${sprite.ax}`);
                    if (!(sprite.ay >= 0 && sprite.ay < sprite.h)) problems.push(`${label} ${name}: ay ${sprite.ay}`);
                }
                const groups = new Map();
                for (const name of Object.keys(data.sprites)) {
                    const match = /^(.*)[.](\\d+)$/.exec(name);
                    if (!match) continue;
                    if (!groups.has(match[1])) groups.set(match[1], []);
                    groups.get(match[1]).push(Number(match[2]));
                }
                for (const [name, frames] of groups) {
                    frames.sort((a, b) => a - b);
                    frames.forEach((frame, index) => {
                        if (frame !== index) problems.push(`${label} ${name}: fotograma ${frame} en el hueco ${index}`);
                    });
                }
            }
            for (const name of personajeNames) if (!LadronPersonaje.sprites[name + '.0']) problems.push(`falta ${name}.0`);
            for (const name of atrezoNames) if (!LadronAtrezo.sprites[name]) problems.push(`falta ${name}`);
            for (const name of atrezoAnimated) if (!LadronAtrezo.sprites[name + '.0']) problems.push(`falta ${name}.0`);
            return problems;
        }""",
        {"personajeNames": PERSONAJE_NAMES, "atrezoNames": ATREZO_NAMES, "atrezoAnimated": ATREZO_ANIMATED},
    )
    page.close()

    assert problems == []


def test_every_scene_variation_gesture_format_and_hour_paints(browser):
    page = browser.new_page()
    page.add_script_tag(path=str(PERSONAJE))
    page.add_script_tag(path=str(ATREZO))
    page.add_script_tag(path=str(DIRECTOR))
    page.add_script_tag(path=str(ESCENA))
    result = page.evaluate(
        """() => {
            const canvas = document.createElement('canvas');
            canvas.width = 160;
            canvas.height = 48;
            const ctx = canvas.getContext('2d');
            const gestures = [null, 'pulgar', 'vinilo_roto', 'encoger', 'patada', 'estatua', 'saludo'];
            const formats = ['flac', 'mp3', 'video'];
            const hours = [3, 12, 20];
            const sources = ['soulseek', 'youtube', 'soundcloud', 'bandcamp', null];
            const bands = ['lenta', 'normal', 'rapida'];
            const errors = [];
            let draws = 0;
            let index = 0;
            const scenes = Object.keys(LadronDirector.VARIATIONS);
            for (const scene of scenes) {
                const variations = ['base', ...LadronDirector.VARIATIONS[scene].variations.map((v) => v.name)];
                for (const variation of variations) {
                    for (const gesture of gestures) {
                        for (const format of formats) {
                            for (const hour of hours) {
                                index += 1;
                                const frame = {
                                    scene, variation, gesture, since: 0,
                                    params: {
                                        format, kind: format === 'video' ? 'video' : 'music',
                                        sack: index % 5, notes: index % 6, place: index % 2 ? 7 : null,
                                        lanes: { soulseek: 'searching', youtube: 'off', soundcloud: 'done', bandcamp: 'off' },
                                        flac: format === 'flac', stack: 1 + (index % 3),
                                        speedBand: bands[index % bands.length], source: sources[index % sources.length],
                                        cheer: index % 2 === 0,
                                    },
                                };
                                try {
                                    LadronEscena.draw(ctx, frame, 1234, { reducedMotion: false, hour });
                                    draws += 1;
                                    const image = ctx.getImageData(0, 0, 160, 48).data;
                                    const alpha = (x, y) => image[(y * 160 + x) * 4 + 3];
                                    let left = null;
                                    let right = null;
                                    for (let x = 0; x < 160; x += 1) {
                                        if (LadronEscena.hitThief(x, 24)) {
                                            if (left === null) left = x;
                                            right = x;
                                        }
                                    }
                                    let top = null;
                                    let bottom = null;
                                    if (left !== null) {
                                        const mid = Math.round((left + right) / 2);
                                        for (let y = 0; y < 48; y += 1) {
                                            if (LadronEscena.hitThief(mid, y)) {
                                                if (top === null) top = y;
                                                bottom = y;
                                            }
                                        }
                                    }
                                    let painted = false;
                                    if (left !== null) {
                                        for (let y = top; y <= bottom && !painted; y += 1) {
                                            for (let x = left; x <= right; x += 1) {
                                                if (alpha(x, y)) { painted = true; break; }
                                            }
                                        }
                                    }
                                    if (!painted) errors.push(`${scene}:${variation}:${gesture}:${format}:${hour} sin ladrón`);
                                } catch (error) {
                                    errors.push(`${scene}:${variation}:${gesture}:${format}:${hour}: ${error.message}`);
                                }
                            }
                        }
                    }
                    for (const hour of hours) {
                        try {
                            LadronEscena.draw(ctx, { scene, variation, gesture: 'saludo', since: 0, params: { format: 'flac' } },
                                1234, { reducedMotion: true, hour });
                            draws += 1;
                        } catch (error) {
                            errors.push(`${scene}:${variation}:reduced:${hour}: ${error.message}`);
                        }
                    }
                }
            }
            return { errors: errors.slice(0, 20), draws, total: errors.length };
        }"""
    )
    page.close()

    assert result["draws"] > 0
    assert result["errors"] == []


SNAPSHOT = {
    "error": None,
    "about": {"name": "joseante", "version": "0", "synopsis": "", "text": "", "url": ""},
    "log_limit": 500,
    "choices": {
        "bitrates": [{"value": "max", "label": "Máximo"}],
        "qualities": [{"value": "flac", "label": "Solo FLAC"}],
    },
    "options": {"play_sound_when_done": False, "convert_mp3": False, "log_lines": 0},
    "urls": {"youtube": "", "spotify": "", "bandcamp": ""},
    "state": {"state": "idle", "tab": "youtube", "queue": [], "elapsed": 0.0},
    "sources": {"rows": [], "notice": "", "notice_warn": False, "account_warning": ""},
    "soulseek_test": {"text": "Sin probar", "state": "idle", "enabled": True},
    "tracks": [],
    "source_states": [],
    "log": [],
    "dialogs": [],
}

FAKE_API = """
window.__calls = [];
window.pywebview = { api: new Proxy({}, { get: (_, name) => (...args) => {
  window.__calls.push([name, ...args]);
  if (name === "ready") return Promise.resolve(window.__snapshot);
  return Promise.resolve({});
} }) };
"""


DIRECTOR_WRAPPER = """
(function () {
  let value;
  Object.defineProperty(window, 'LadronDirector', {
    configurable: true,
    get: () => value,
    set: (next) => {
      value = next;
      const create = next.create;
      next.create = function (options) {
        const director = create.call(next, options);
        const update = director.update;
        window.__directorUpdates = 0;
        director.update = function (signals) {
          window.__directorUpdates += 1;
          return update.call(director, signals);
        };
        return director;
      };
    },
  });
})();
"""


def open_view(browser, reduced_motion=None, viewport=None, scale=None):
    options = {"viewport": viewport or {"width": 1085, "height": 940}}
    if scale is not None:
        options["device_scale_factor"] = scale
    if reduced_motion is not None:
        options["reduced_motion"] = reduced_motion
    context = browser.new_context(**options)
    page = context.new_page()
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on("console", lambda message: problems.append(message.text) if message.type == "error" else None)
    page.add_init_script(FAKE_API + "window.__snapshot = " + json.dumps(SNAPSHOT) + ";" + DIRECTOR_WRAPPER)
    page.goto(INDEX_URL)
    page.wait_for_function("window.__calls.length > 0 && document.body.dataset.job !== undefined")
    return context, page, problems


@pytest.fixture
def view_page(browser):
    context, page, problems = open_view(browser)
    yield page
    context.close()
    assert problems == []


@pytest.fixture
def reduced_page(browser):
    context, page, problems = open_view(browser, reduced_motion="reduce")
    yield page
    context.close()
    assert problems == []


def wrap_thief_draws(page):
    page.evaluate(
        """() => {
            window.__thiefDraws = 0;
            window.__thiefGestures = [];
            const original = LadronEscena.draw;
            LadronEscena.draw = function (ctx, frame, now, options) {
                window.__thiefDraws += 1;
                window.__thiefLastGesture = frame.gesture;
                if (frame.gesture) window.__thiefGestures.push(frame.gesture);
                return original.apply(this, arguments);
            };
        }"""
    )


def test_hidden_window_stops_the_scene(view_page):
    page = view_page
    wrap_thief_draws(page)
    page.wait_for_timeout(300)
    page.evaluate(
        """() => {
            Object.defineProperty(document, 'hidden', {configurable: true, get: () => true});
            document.dispatchEvent(new Event('visibilitychange'));
        }"""
    )
    page.wait_for_timeout(100)
    page.evaluate("window.__thiefDraws = 0")
    page.wait_for_timeout(500)

    assert page.evaluate("window.__thiefDraws") == 0


def test_repose_draws_at_most_eight_frames_per_second(view_page):
    page = view_page
    wrap_thief_draws(page)
    page.wait_for_timeout(300)
    page.evaluate("window.__thiefDraws = 0")
    page.wait_for_timeout(1000)
    draws = page.evaluate("window.__thiefDraws")

    assert 1 <= draws <= 9


def test_repose_updates_the_director_at_most_eight_times_per_second(view_page):
    page = view_page
    page.wait_for_function("typeof window.__directorUpdates !== 'undefined'")
    page.evaluate("window.__directorUpdates = 0")
    page.wait_for_timeout(1000)
    updates = page.evaluate("window.__directorUpdates")

    assert 1 <= updates <= 9


def track_event(phase, source, attempt, error=""):
    return {"type": "track", "index": 0, "number": 1, "title": "a", "artist": "b", "phase": phase,
            "source": source, "user": "u", "ext": ".flac", "bitrate": 0, "fraction": 0.0,
            "bytes": 0, "total": 0, "speed": 0.0, "place": 4, "waited": 0.0, "wait_limit": 0.0,
            "attempt": attempt, "attempts": 2, "error": error}


def start_music_job(page):
    page.evaluate("(events) => window.joseante.apply(events)", [
        {"type": "state", "state": "running", "tab": "spotify", "queue": [], "elapsed": 1.0},
        {"type": "job", "kind": "music", "title": "x", "total": 2, "mp3": False},
    ])


def test_queue_switch_to_another_source_is_the_alternative_signal(view_page):
    page = view_page
    page.evaluate(
        """() => {
            window.__thiefParams = [];
            const original = LadronEscena.draw;
            LadronEscena.draw = function (ctx, frame, now, options) {
                if (frame.params) window.__thiefParams.push(Boolean(frame.params.alternativeTaken));
                return original.apply(this, arguments);
            };
        }"""
    )
    start_music_job(page)
    page.evaluate("(events) => window.joseante.apply(events)", [track_event("en-cola", "soulseek", 1)])
    page.wait_for_timeout(500)
    assert page.evaluate("window.__thiefParams.includes(true)") is False

    page.evaluate("(events) => window.joseante.apply(events)",
                  [track_event("encontrada", "youtube", 2, "sin turno en Soulseek → YouTube")])
    page.wait_for_timeout(500)
    assert page.evaluate("window.__thiefParams.includes(true)") is True


def test_failed_attempt_with_another_candidate_shrugs_and_final_failure_breaks(view_page):
    page = view_page
    wrap_thief_draws(page)
    start_music_job(page)
    page.evaluate("(events) => window.joseante.apply(events)", [track_event("bajando", "soulseek", 1)])
    page.wait_for_timeout(300)
    page.evaluate("(events) => window.joseante.apply(events)",
                  [track_event("encontrada", "youtube", 2, "error en Soulseek → YouTube")])
    page.wait_for_timeout(500)
    assert "encoger" in page.evaluate("window.__thiefGestures")
    assert "vinilo_roto" not in page.evaluate("window.__thiefGestures")

    # Un fallo con un gesto en curso no lanza otro: se espera a que acabe.
    page.wait_for_function("window.__thiefLastGesture === null", timeout=5000)
    page.evaluate("(events) => window.joseante.apply(events)", [track_event("fallida", "youtube", 2, "sin datos")])
    page.wait_for_timeout(500)
    assert "vinilo_roto" in page.evaluate("window.__thiefGestures")


def test_cancel_button_puts_the_thief_away_before_the_job_stops(view_page):
    page = view_page
    page.evaluate(
        """() => {
            window.__thiefScenes = [];
            const original = LadronEscena.draw;
            LadronEscena.draw = function (ctx, frame) {
                window.__thiefScenes.push(frame.scene);
                return original.apply(this, arguments);
            };
        }"""
    )
    start_music_job(page)
    page.evaluate("(events) => window.joseante.apply(events)", [track_event("bajando", "soulseek", 1)])
    page.wait_for_timeout(300)
    page.click("#btn-cancel")
    # El trabajo sigue «running» mientras paran sus hilos: el ladrón ya recoge.
    page.wait_for_function("window.__thiefScenes.at(-1) === 'cancelado'", timeout=3000)
    page.evaluate("(events) => window.joseante.apply(events)",
                  [{"type": "state", "state": "cancelled", "tab": "spotify", "queue": [], "elapsed": 3.0}])
    page.wait_for_timeout(300)
    assert page.evaluate("window.__thiefScenes.at(-1)") == "cancelado"
    assert page.evaluate("view.cancelRequested") is False


def test_reduced_motion_only_paints_when_the_scene_changes(reduced_page):
    page = reduced_page
    wrap_thief_draws(page)
    page.wait_for_timeout(1200)
    assert page.evaluate("window.__thiefDraws") == 0

    page.evaluate(
        "(events) => window.joseante.apply(events)",
        [
            {"type": "state", "state": "running", "tab": "spotify", "queue": [], "elapsed": 1.0},
            {"type": "job", "kind": "music", "title": "x", "total": 2, "mp3": False},
        ],
    )
    page.wait_for_timeout(900)

    assert page.evaluate("window.__thiefDraws") >= 1


# --- Coreografía con contexto de grabación (arreglos 4-8) ---

SCENE_HELPERS = """
window.__record = function (frame, now, options) {
  const pixels = new Map();
  const ctx = {
    canvas: {width: 160, height: 48},
    fillStyle: "",
    imageSmoothingEnabled: true,
    setTransform() {},
    clearRect() { pixels.clear(); },
    fillRect(x, y, w, h) {
      for (let yy = y; yy < y + h; yy += 1) {
        for (let xx = x; xx < x + w; xx += 1) pixels.set(xx + "," + yy, this.fillStyle);
      }
    },
    drawImage() {},
  };
  LadronEscena.draw(ctx, frame, now, options || {});
  return Array.from(pixels.entries());
};

window.__recordCalls = function (frame, now, options) {
  const calls = [];
  const ctx = {
    canvas: {width: 160, height: 48},
    fillStyle: "",
    imageSmoothingEnabled: true,
    setTransform() {},
    clearRect() { calls.length = 0; },
    fillRect(x, y, w, h) {
      for (let yy = y; yy < y + h; yy += 1) {
        for (let xx = x; xx < x + w; xx += 1) calls.push([xx, yy, this.fillStyle]);
      }
    },
    drawImage() {},
  };
  LadronEscena.draw(ctx, frame, now, options || {});
  return calls;
};

/* `ignore`: color que puede tapar el sprite (la cifra del numerito, en hueso). */
window.__find = function (entries, sprite, flip, format, ignore) {
  const palette = LadronPersonaje.palette;
  const vinyl = {flac: ["O", "b"], mp3: ["G", "d"], video: ["p", "P"]};
  const colorOf = (ch) => {
    if (ch === "V") ch = vinyl[format][0];
    else if (ch === "v") ch = vinyl[format][1];
    return palette[ch];
  };
  const map = new Map(entries);
  const pixels = [];
  for (let r = 0; r < sprite.h; r += 1) {
    for (let c = 0; c < sprite.w; c += 1) {
      const ch = sprite.rows[r].charAt(flip ? sprite.w - 1 - c : c);
      if (ch !== ".") pixels.push([c, r, colorOf(ch)]);
    }
  }
  if (!pixels.length) return [];
  const sig = pixels[0];
  const ax = flip ? sprite.w - 1 - sprite.ax : sprite.ax;
  const found = [];
  for (const [key, color] of map) {
    if (color !== sig[2]) continue;
    const [px, py] = key.split(",").map(Number);
    const tx = px - sig[0];
    const ty = py - sig[1];
    let ok = true;
    for (const [dx, dy, expected] of pixels) {
      const got = map.get((tx + dx) + "," + (ty + dy));
      if (got !== expected && !(ignore && got === ignore)) { ok = false; break; }
    }
    if (ok) found.push({x: tx + ax, y: ty + sprite.ay, left: tx, top: ty,
      right: tx + sprite.w - 1, bottom: ty + sprite.h - 1});
  }
  return found;
};

window.__findSprite = function (entries, source, name, flip, format) {
  const sprite = source === "atrezo" ? LadronAtrezo.sprites[name] : LadronPersonaje.sprites[name];
  return sprite ? window.__find(entries, sprite, flip, format) : [];
};

window.__findAny = function (entries, source, base, flip, format, ignore) {
  const sprites = source === "atrezo" ? LadronAtrezo.sprites : LadronPersonaje.sprites;
  const out = [];
  for (let frame = 0; ; frame += 1) {
    const key = base + "." + frame;
    if (!sprites[key]) break;
    const found = window.__find(entries, sprites[key], flip, format, ignore);
    if (found.length) out.push({frame: frame, ...found[0]});
  }
  return out;
};

window.__findCalls = function (calls, sprite, flip, format) {
  const palette = LadronPersonaje.palette;
  const vinyl = {flac: ["O", "b"], mp3: ["G", "d"], video: ["p", "P"]};
  const colorOf = (ch) => {
    if (ch === "V") ch = vinyl[format][0];
    else if (ch === "v") ch = vinyl[format][1];
    return palette[ch];
  };
  const set = new Set(calls.map(([x, y, color]) => x + "," + y + "," + color));
  const pixels = [];
  for (let r = 0; r < sprite.h; r += 1) {
    for (let c = 0; c < sprite.w; c += 1) {
      const ch = sprite.rows[r].charAt(flip ? sprite.w - 1 - c : c);
      if (ch !== ".") pixels.push([c, r, colorOf(ch)]);
    }
  }
  if (!pixels.length) return [];
  const sig = pixels[0];
  const ax = flip ? sprite.w - 1 - sprite.ax : sprite.ax;
  const found = [];
  for (const [x, y, color] of calls) {
    if (color !== sig[2]) continue;
    const tx = x - sig[0];
    const ty = y - sig[1];
    let ok = true;
    for (const [dx, dy, expected] of pixels) {
      if (!set.has((tx + dx) + "," + (ty + dy) + "," + expected)) { ok = false; break; }
    }
    if (ok) found.push({x: tx + ax, y: ty + sprite.ay, left: tx, top: ty,
      right: tx + sprite.w - 1, bottom: ty + sprite.h - 1});
  }
  return found;
};

window.__findCallsAny = function (calls, source, base, flip, format) {
  const sprites = source === "atrezo" ? LadronAtrezo.sprites : LadronPersonaje.sprites;
  const out = [];
  for (let frame = 0; ; frame += 1) {
    const key = base + "." + frame;
    if (!sprites[key]) break;
    const found = window.__findCalls(calls, sprites[key], flip, format);
    if (found.length) out.push({frame: frame, ...found[0]});
  }
  return out;
};
"""


@pytest.fixture
def scene_page(browser):
    page = browser.new_page(viewport={"width": 1000, "height": 400})
    for path in (PERSONAJE, ATREZO, DIRECTOR, ESCENA):
        page.add_script_tag(path=str(path))
    page.add_script_tag(content=SCENE_HELPERS)
    yield page
    page.close()


def record(page, frame, now=0):
    return page.evaluate("([frame, now]) => window.__record(frame, now, {hour: 12})", [frame, now])


def record_calls(page, frame, now=0):
    return page.evaluate("([frame, now]) => window.__recordCalls(frame, now, {hour: 12})", [frame, now])


def find_calls_any(page, calls, source, base, flip=False, format="flac"):
    return page.evaluate(
        "([calls, source, base, flip, format]) => window.__findCallsAny(calls, source, base, flip, format)",
        [calls, source, base, flip, format],
    )


def find_sprite(page, entries, source, name, flip=False, format="flac"):
    return page.evaluate(
        "([entries, source, name, flip, format]) => window.__findSprite(entries, source, name, flip, format)",
        [entries, source, name, flip, format],
    )


def find_any(page, entries, source, base, flip=False, format="flac", ignore=None):
    return page.evaluate(
        "([entries, source, base, flip, format, ignore]) => window.__findAny(entries, source, base, flip, format, ignore)",
        [entries, source, base, flip, format, ignore],
    )


def recording_frame(scene, variation="base", params=None, gesture=None):
    values = {"format": "flac", "kind": "music", "sack": 0, "notes": 0, "place": None,
              "total": 0, "stack": 1, "speedBand": "normal", "source": None,
              "flac": False, "cheer": False}
    values.update(params or {})
    return {"scene": scene, "variation": variation, "gesture": gesture, "since": 0, "params": values}


def overlaps(a, b):
    return not (a["right"] < b["left"] or b["right"] < a["left"]
                or a["bottom"] < b["top"] or b["bottom"] < a["top"])


def coral_inside(page, entries, left, right, top, bottom):
    return page.evaluate(
        """([entries, left, right, top, bottom]) => entries.some(([key, color]) => {
            if (color !== LadronPersonaje.palette.C) return false;
            const [x, y] = key.split(',').map(Number);
            return x >= left && x <= right && y >= top && y <= bottom;
        })""",
        [entries, left, right, top, bottom],
    )


def test_cancelled_choreography_does_not_start_again(scene_page):
    """Abre, entorna y cierra la caja una sola vez; después se queda quieto."""
    page = scene_page
    for now in (5000, 6300, 9000, 20000):
        record(page, recording_frame("cancelado"), now)
        assert page.evaluate("LadronEscena.pose().sprite") == "quieto", now


def test_downloading_return_faces_left(scene_page):
    page = scene_page
    # A 18 px/s: llega a x 107 (0,17 s), espera 0,25, compara vinilos 1,5 y
    # se vuelve hacia el saco con el bueno entre 1,92 y 2,39 s.
    calls = record_calls(page, recording_frame(
        "bajando", params={"speedBand": "normal", "stack": 1}), 2100)
    back = find_calls_any(page, calls, "personaje", "llevar_vinilo", True)
    assert any(103 <= item["x"] <= 107 and item["y"] == 45 for item in back)
    assert find_calls_any(page, calls, "personaje", "llevar_vinilo", False) == []


def test_opening_walks_to_the_door_and_hides_asomar(scene_page):
    page = scene_page
    entries = record(page, recording_frame("abriendo"), 300)
    walk = find_any(page, entries, "personaje", "andar", False)
    assert any(104 < item["x"] < 112 for item in walk)

    entries = record(page, recording_frame("abriendo"), 1000)
    assert coral_inside(page, entries, 94, 121, 16, 45) is False


def test_downloading_base_never_enters_the_safe(scene_page):
    page = scene_page
    # Dentro de la caja se pintaba detrás de los estantes y desaparecía.
    loop = page.evaluate("LadronEscena.durations['bajando:base']")
    for time in range(0, loop, 250):
        entries = record(page, recording_frame("bajando"), time)
        # El cigarrillo (coral) siempre a la vista, fuera de la caja.
        assert coral_inside(page, entries, 0, 119, 0, 47), time
        assert coral_inside(page, entries, 120, 157, 0, 47) is False, time

    calls = record_calls(page, recording_frame("bajando"), 1000)
    assert find_calls_any(page, calls, "personaje", "dos_vinilos", False)


def test_downloading_hide_variation_keeps_the_thief_out_of_the_door(scene_page):
    page = scene_page
    record(page, recording_frame("bajando"), 0)
    entries = record(page, recording_frame("bajando", "esconderse"), 2000)
    assert coral_inside(page, entries, 99, 110, 16, 45) is False


def test_fast_download_drops_the_hat_once_and_picks_it_up(scene_page):
    page = scene_page
    fast = recording_frame("bajando", params={"speedBand": "rapida"})
    # A 32 px/s: corre sin gorro hasta x 110 y vuelve a por él (x 101) antes de 0,72 s.
    calls = record_calls(page, fast, 100)
    assert find_calls_any(page, calls, "personaje", "correr_sin_gorro", False)
    assert any(item["y"] == 45 for item in find_calls_any(page, calls, "personaje", "gorro_suelo", False))
    # Con el gorro recogido corre con él hacia la caja y sale cargado: un solo gorro.
    calls = record_calls(page, fast, 800)
    assert find_calls_any(page, calls, "personaje", "correr", False)
    assert not any(item["y"] == 45 for item in find_calls_any(page, calls, "personaje", "gorro_suelo", False))
    calls = record_calls(page, fast, 2950)
    assert find_calls_any(page, calls, "personaje", "llevar_vinilo", True)
    assert not any(item["y"] == 45 for item in find_calls_any(page, calls, "personaje", "gorro_suelo", False))


def test_downloading_variation_lasts_its_walk_plus_the_gesture(scene_page):
    page = scene_page
    duration = page.evaluate("LadronEscena.durations['bajando:mirar_portada']")
    # A puntillas (11 px/s), de x 132 dentro de la caja a x 68 hay 66 px: unos 6 s.
    assert duration >= 6000 + 3000
    record(page, recording_frame("bajando", params={"speedBand": "lenta"}), 2000)
    frame = recording_frame("bajando", "mirar_portada", params={"speedBand": "lenta"})
    entries = record(page, frame, duration - 200)
    found = find_any(page, entries, "personaje", "mirar_portada", True)
    assert any(item["x"] == 68 for item in found)


def test_downloading_base_starts_where_the_variation_left_him(scene_page):
    page = scene_page
    record(page, recording_frame("bajando", "mirar_portada"), 0)
    record(page, recording_frame("bajando", "mirar_portada"), 20000)
    # Sigue desde x 68 con el vinilo que miraba, camino del saco (no desaparece).
    entries = record(page, recording_frame("bajando"), 0)
    carry = find_any(page, entries, "personaje", "llevar_vinilo", False)
    assert any(item["x"] == 68 for item in carry)


def test_queue_place_over_nine_shows_nine(scene_page):
    page = scene_page
    window = """([entries]) => entries.filter(([key]) => {
        const [x, y] = key.split(',').map(Number);
        return x >= 142 && x <= 145 && y >= 22 && y <= 26;
    }).sort()"""
    nine = page.evaluate(window, [record(page, recording_frame("turno_soulseek", params={"place": 9}))])
    twelve = page.evaluate(window, [record(page, recording_frame("turno_soulseek", params={"place": 12}))])
    assert nine == twelve


def test_broken_vinyl_gesture_throws_over_the_shoulder(scene_page):
    page = scene_page
    frame = recording_frame("reposo", gesture="vinilo_roto")
    record(page, frame, 800)
    entries = record(page, frame, 1500)
    assert find_any(page, entries, "personaje", "tirar_hombro", True)


def test_queue_stand_when_the_place_drops(scene_page):
    page = scene_page
    record(page, recording_frame("turno_soulseek", params={"place": 10}), 0)
    entries = record(page, recording_frame("turno_soulseek", params={"place": 5}), 100)
    bone = page.evaluate("LadronPersonaje.palette.W")
    assert find_any(page, entries, "personaje", "levantarse_un_poco", False, ignore=bone)
    entries = record(page, recording_frame("turno_soulseek", params={"place": 5}), 1500)
    assert find_any(page, entries, "personaje", "levantarse_un_poco", False, ignore=bone) == []


def test_queue_place_drop_during_a_gesture_still_stands(scene_page):
    page = scene_page
    bone = page.evaluate("LadronPersonaje.palette.W")
    record(page, recording_frame("turno_soulseek", params={"place": 10}), 0)
    record(page, recording_frame("turno_soulseek", params={"place": 10}, gesture="pulgar"), 100)
    record(page, recording_frame("turno_soulseek", params={"place": 5}, gesture="pulgar"), 200)
    entries = record(page, recording_frame("turno_soulseek", params={"place": 5}), 400)
    assert find_any(page, entries, "personaje", "levantarse_un_poco", False, ignore=bone)


def test_long_plan_follows_total_not_notes(scene_page):
    page = scene_page
    short = record(page, recording_frame("leyendo", params={"total": 2, "notes": 4}))
    assert find_sprite(page, short, "atrezo", "plano.abierto", False)
    assert find_sprite(page, short, "atrezo", "plano.largo", False) == []

    long = record(page, recording_frame("leyendo", params={"total": 25, "notes": 0}))
    assert find_sprite(page, long, "atrezo", "plano.largo", False)
    assert find_sprite(page, long, "atrezo", "plano.abierto", False) == []


def test_machines_thief_and_sack_do_not_overlap(scene_page):
    page = scene_page
    entries = record(page, recording_frame("convirtiendo", params={"sack": 2}))
    sack = find_sprite(page, entries, "atrezo", "saco.2", False)[0]
    press = find_sprite(page, entries, "atrezo", "prensa", False)[0]
    thief = find_any(page, entries, "personaje", "prensa", True)[0]
    assert not overlaps(press, sack)
    assert not overlaps(thief, sack)
    assert thief["left"] - 1 <= press["right"] < thief["right"]

    entries = record(page, recording_frame("convirtiendo", params={"sack": 2, "kind": "video", "format": "video"}))
    can = find_sprite(page, entries, "atrezo", "lata.2", False, "video")[0]
    moviola = find_sprite(page, entries, "atrezo", "moviola", False, "video")[0]
    thief = find_any(page, entries, "personaje", "moviola", True, "video")[0]
    assert not overlaps(moviola, can)
    assert not overlaps(thief, can)
    assert thief["left"] - 1 <= moviola["right"] < thief["right"]


# ---------- Transiciones entre escenas, variaciones y gestos ----------

TRANSITION_HELPERS = """
(() => {
  const W = 160;
  const H = 48;
  const buf = new Array(W * H);
  const ctx = {
    canvas: {width: W, height: H},
    fillStyle: "",
    imageSmoothingEnabled: true,
    setTransform() {},
    clearRect() { buf.fill(undefined); },
    fillRect(x, y, w, h) {
      for (let yy = y; yy < y + h; yy += 1) {
        if (yy < 0 || yy >= H) continue;
        for (let xx = x; xx < x + w; xx += 1) if (xx >= 0 && xx < W) buf[yy * W + xx] = this.fillStyle;
      }
    },
    drawImage() {},
  };
  const palette = LadronPersonaje.palette;
  const colorOf = (ch) => palette[ch === "V" ? "O" : ch === "v" ? "b" : ch];

  /* Píxeles de un sprite en pantalla: [índice, o -1 si cae fuera; color]. */
  function pixelsOf(sprite, x, y, flip) {
    const ax = flip ? sprite.w - 1 - sprite.ax : sprite.ax;
    const out = [];
    for (let r = 0; r < sprite.h; r += 1) {
      for (let c = 0; c < sprite.w; c += 1) {
        const ch = sprite.rows[r].charAt(flip ? sprite.w - 1 - c : c);
        if (ch === ".") continue;
        const px = x - ax + c;
        const py = y - sprite.ay + r;
        out.push([px >= 0 && px < W && py >= 0 && py < H ? py * W + px : -1, colorOf(ch)]);
      }
    }
    return out;
  }

  /* Firma de cada estado de la caja: sus píxeles donde los tres estados difieren. */
  const place = LadronAtrezo.places.caja;
  const states = ["cerrada", "entornada", "abierta"];
  const maps = states.map((name) => {
    const map = new Map();
    for (const [i, color] of pixelsOf(LadronAtrezo.sprites["caja." + name], place.x, place.y, false)) map.set(i, color);
    return map;
  });
  const signatures = maps.map((map) => Array.from(map.entries()).filter(([i, color]) =>
    maps.some((other) => other.get(i) !== color)));

  function safeState() {
    let best = null;
    let bestScore = -1;
    signatures.forEach((sig, n) => {
      const score = sig.filter(([i, color]) => buf[i] === color).length / sig.length;
      if (score > bestScore) { bestScore = score; best = states[n]; }
    });
    return best;
  }

  /* Fracción visible del ladrón: la mejor entre los fotogramas de su sprite. */
  function visibleFraction(pose) {
    const sprites = LadronPersonaje.sprites;
    const frames = [];
    for (let n = 0; sprites[pose.sprite + "." + n]; n += 1) frames.push(sprites[pose.sprite + "." + n]);
    if (!frames.length && sprites[pose.sprite]) frames.push(sprites[pose.sprite]);
    let best = 0;
    for (const sprite of frames) {
      const pixels = pixelsOf(sprite, pose.x, pose.y, pose.flip);
      const seen = pixels.filter(([i, color]) => i >= 0 && buf[i] === color).length;
      best = Math.max(best, seen / pixels.length);
    }
    return best;
  }

  /* Alto del ladrón (del suelo a la coronilla) en un fotograma de su sprite. */
  function heightOf(sprite, frame) {
    const sprites = LadronPersonaje.sprites;
    const found = sprites[sprite + "." + frame] || sprites[sprite + ".0"] || sprites[sprite];
    if (!found) return null;
    return found.ay - found.rows.findIndex((row) => /[^.]/.test(row));
  }
  const standing = heightOf("quieto", 0);
  /* Agachado de verdad: la cabeza al menos 3 px más baja que de pie. */
  const crouched = (f) => f.height !== null && f.height <= standing - 3;
  /* Sentado (taburete, saco, suelo) y el paso intermedio al levantarse o sentarse. */
  const SEATED = new Set(["taburete", "periodico", "solitario", "mirar_techo", "sentado_dormitar", "dormido"]);
  const HALF_STAND = new Set(["levantarse_un_poco"]);

  function sample(frame, now) {
    LadronEscena.draw(ctx, frame, now, {hour: 12});
    const pose = LadronEscena.pose();
    const fraction = visibleFraction(pose);
    return {
      x: pose.x, y: pose.y, sprite: pose.sprite, gesture: frame.gesture,
      height: heightOf(pose.sprite, pose.frame), fraction,
      safe: safeState(), visible: fraction >= 0.5,
      props: [pose.plano || "", pose.prensa ? "prensa" : "", pose.moviola ? "moviola" : ""].join("|"),
    };
  }

  window.__sampleThief = sample;

  /* Recorre cada origen -> destino a 8 fps a través del cambio y devuelve las incoherencias. */
  window.__checkTransitions = function (cases, options) {
    const errors = [];
    const step = 125;
    for (const item of cases) {
      const params = Object.assign({}, options.params, item.params || {});
      const origin = {scene: item.from[0], variation: item.from[1], gesture: null, since: 0, params};
      const target = {scene: item.to[0], variation: item.to[1], gesture: null, since: item.at, params};
      sample(origin, 0);
      const frames = [];
      for (let t = item.at - options.before; t < item.at; t += step) frames.push(sample(origin, t));
      for (let t = item.at; t <= item.at + options.after; t += step) {
        const dt = t - item.at;
        const gesture = item.gesture && dt >= 300 && dt < 1300 ? item.gesture : null;
        frames.push(sample(Object.assign({}, target, {gesture}), t));
      }
      const name = item.from.join(":") + " -> " + item.to.join(":") + " @" + item.at
        + (item.gesture ? " +" + item.gesture : "");
      /* Desaparecer o aparecer solo vale por un borde del lienzo o tras el canto
       * de la caja (en x 103 o más el cuerpo ya pisa su canto, en x 110). */
      const edge = (f) => f.x >= W - 10 || f.x <= 10 || f.x >= 103;
      const canvasEdge = (f) => f.x >= W - 10 || f.x <= 10;
      for (let n = 1; n < frames.length; n += 1) {
        const a = frames[n - 1];
        const b = frames[n];
        const when = " (fotograma " + n + ")";
        if (Math.abs(b.x - a.x) > options.maxStep || Math.abs(b.y - a.y) > options.maxStep) {
          errors.push(name + ": salta de " + a.x + "," + a.y + " a " + b.x + "," + b.y + when);
        }
        if ((a.safe === "abierta" && b.safe === "cerrada") || (a.safe === "cerrada" && b.safe === "abierta")) {
          errors.push(name + ": caja de " + a.safe + " a " + b.safe + " sin entornar" + when);
        }
        if (!a.gesture && !b.gesture && a.visible !== b.visible && !(edge(a) && edge(b))) {
          errors.push(name + ": " + (b.visible ? "aparece" : "desaparece") + " en " + b.x + "," + b.y + when);
        }
        if (a.props !== b.props && !(crouched(a) && crouched(b))) {
          errors.push(name + ": atrezo de [" + a.props + "] a [" + b.props + "] sin agacharse" + when);
        }
        if (SEATED.has(a.sprite) !== SEATED.has(b.sprite) && !HALF_STAND.has(a.sprite) && !HALF_STAND.has(b.sprite)) {
          errors.push(name + ": de " + a.sprite + " a " + b.sprite + (SEATED.has(a.sprite) ? " sin levantarse" : " sin sentarse") + when);
        }
        /* Tras la caja sale y entra andando: el trozo visible cambia poco a poco
         * (salvo cuando la puerta se le pone delante al abrirse, en abriendo). */
        const doorMoves = a.safe !== b.safe || a.sprite === "asomar" || b.sprite === "asomar";
        if (!a.gesture && !b.gesture && !doorMoves && Math.abs(b.fraction - a.fraction) > 0.5
          && !(canvasEdge(a) || canvasEdge(b))) {
          errors.push(name + ": visible de " + a.fraction.toFixed(2) + " a " + b.fraction.toFixed(2)
            + " de golpe en " + b.x + "," + b.y + when);
        }
      }
    }
    return errors;
  };
})();
"""

TRANSITION_PARAMS = {
    "format": "flac", "kind": "music", "sack": 2, "notes": 2, "place": None, "total": 3,
    "stack": 2, "speedBand": "normal", "source": "soulseek", "flac": False, "cheer": True,
    "lanes": {**LANES, "soulseek": "searching"},
}
TRANSITION_OPTIONS = {"before": 1500, "after": 9000, "maxStep": 5, "params": TRANSITION_PARAMS}
GESTURES = ["pulgar", "vinilo_roto", "encoger", "patada", "estatua", "saludo"]


@pytest.fixture
def transition_page(browser):
    page = browser.new_page()
    for path in (PERSONAJE, ATREZO, DIRECTOR, ESCENA):
        page.add_script_tag(path=str(path))
    page.add_script_tag(content=TRANSITION_HELPERS)
    yield page
    page.close()


def scene_keys(page):
    return page.evaluate("""() => Object.keys(LadronDirector.VARIATIONS).flatMap((scene) =>
        [[scene, 'base'], ...LadronDirector.VARIATIONS[scene].variations.map((v) => [scene, v.name])])""")


def check_transitions(page, cases):
    return page.evaluate("([cases, options]) => window.__checkTransitions(cases, options)",
                         [cases, TRANSITION_OPTIONS])


def test_hiding_leaves_and_comes_back_by_the_right_edge(transition_page):
    """El foco barre con el ladrón fuera del lienzo; sale y vuelve andando por la derecha."""
    page = transition_page
    errors = check_transitions(page, [
        {"from": ["bajando", "base"], "to": ["bajando", "esconderse"], "at": 2000},
        {"from": ["bajando", "esconderse"], "to": ["bajando", "base"], "at": 6000},
        {"from": ["bajando", "esconderse"], "to": ["bajando", "base"], "at": 13000},
    ])
    assert errors == []
    duration = page.evaluate("LadronEscena.durations['bajando:esconderse']")
    frame = {"scene": "bajando", "variation": "esconderse", "since": 0, "gesture": None,
             "params": TRANSITION_PARAMS}
    poses = [page.evaluate("([f, n]) => window.__sampleThief(f, n)", [frame, now])
             for now in range(0, duration, 250)]
    assert max(item["x"] for item in poses) >= 170, "sale entero por el margen derecho"
    assert poses[-1]["x"] < 120 and poses[-1]["visible"], "y vuelve a entrar hasta los estantes"


def test_safe_opens_and_closes_with_the_thief_between_scenes(transition_page):
    errors = check_transitions(transition_page, [
        {"from": ["bajando", "base"], "to": ["leyendo", "base"], "at": 2000},
        {"from": ["leyendo", "base"], "to": ["bajando", "base"], "at": 6000},
        {"from": ["bajando", "base"], "to": ["convirtiendo", "base"], "at": 2100},
        {"from": ["buscando", "base"], "to": ["turno_soulseek", "base"], "at": 3000},
        {"from": ["bajando", "base"], "to": ["terminado", "base"], "at": 2100},
        {"from": ["buscando", "base"], "to": ["cancelado", "base"], "at": 3000},
    ])
    assert errors == []


def test_stands_up_from_the_stool_before_walking(transition_page):
    """Del taburete (y del saco o del suelo) a andar, y al revés, pasa por medio incorporado."""
    errors = check_transitions(transition_page, [
        {"from": ["turno_soulseek", "base"], "to": ["buscando", "base"], "at": 3000},
        {"from": ["turno_soulseek", "periodico"], "to": ["bajando", "base"], "at": 3000},
        {"from": ["buscando", "base"], "to": ["turno_soulseek", "base"], "at": 3000},
        {"from": ["dormido", "base"], "to": ["reposo", "base"], "at": 3000},
        {"from": ["reposo", "base"], "to": ["reposo", "dormitar"], "at": 3000},
    ])
    assert errors == []


def test_error_walks_in_and_out_from_behind_the_safe(transition_page):
    errors = check_transitions(transition_page, [
        {"from": ["error", "base"], "to": ["reposo", "base"], "at": 3000},
        {"from": ["error", "base"], "to": ["leyendo", "base"], "at": 3000},
        {"from": ["leyendo", "base"], "to": ["error", "base"], "at": 3000},
    ])
    assert errors == []


def test_props_change_while_he_crouches(transition_page):
    errors = check_transitions(transition_page, [
        {"from": ["bajando", "base"], "to": ["leyendo", "base"], "at": 2100},
        {"from": ["leyendo", "base"], "to": ["reposo", "base"], "at": 3000},
        {"from": ["reposo", "base"], "to": ["convirtiendo", "base"], "at": 3000},
        {"from": ["convirtiendo", "base"], "to": ["leyendo", "base"], "at": 3000},
    ])
    assert errors == []


# Plazos del director (ladron-director.js) de las escenas que acaban solas.
TIMED_SCENES = {"abriendo": 3000, "terminado": 8000, "cancelado": 5000, "error": 10000}


def test_director_waits_for_the_prologue_of_timed_scenes(transition_page):
    """Director y escena juntos a 8 fps: abriendo, terminado, cancelado y error
    duran su plazo contado desde que acaba el prólogo, no desde que empiezan."""
    timeline = [
        (0, {"jobState": "running", "phases": {"encontrada": 4}, "total": 4}),
        (8000, {"jobState": "running", "phases": {"bajando": 1}, "downloadingSource": "soulseek", "total": 4}),
        (20000, {"jobState": "finished", "done": 4, "total": 4}),
        (40000, {"jobState": "running", "phases": {"encontrada": 4}, "total": 4}),
        (46000, {"jobState": "running", "phases": {"bajando": 1}, "downloadingSource": "soulseek", "total": 4}),
        (56000, {"jobState": "cancelled", "total": 4}),
        (70000, {"jobState": "running", "phases": {"bajando": 1}, "downloadingSource": "soulseek", "total": 4}),
        (80000, {"jobState": "failed", "total": 4}),
    ]
    steps = [{"now": now, **signal(now, **values)} for now, values in timeline]
    spans = transition_page.evaluate("""(steps) => {
        const director = LadronDirector.create({
            durations: LadronEscena.durations, transitionLeft: LadronEscena.transitionLeft});
        const spans = [];
        let current = null;
        for (let now = 0, i = 0; now < 100000; now += 125) {
            while (i + 1 < steps.length && steps[i + 1].now <= now) i += 1;
            const frame = director.update(Object.assign({}, steps[i], {now}));
            window.__sampleThief(frame, now);
            if (!current || current.scene !== frame.scene) {
                if (current) current.end = now;
                current = {scene: frame.scene, start: now, prologue: LadronEscena.transitionLeft(frame.scene, now)};
                spans.push(current);
            }
        }
        return spans;
    }""", steps)
    timed = [span for span in spans if span["scene"] in TIMED_SCENES and "end" in span]
    assert {span["scene"] for span in timed} == set(TIMED_SCENES), spans
    assert any(span["prologue"] > 0 for span in timed), "algún prólogo que esperar"
    for span in timed:
        assert span["end"] - span["start"] >= span["prologue"] + TIMED_SCENES[span["scene"]] - 250, span


@pytest.mark.parametrize("at", [2100, 6000, 12000])
def test_every_transition_is_continuous(transition_page, at):
    """Todas las parejas origen -> destino (escenas y variaciones); a 6 s, con un gesto encima."""
    keys = scene_keys(transition_page)
    cases = []
    for i, origin in enumerate(keys):
        for j, target in enumerate(keys):
            if origin != target:
                gesture = GESTURES[(i + j) % len(GESTURES)] if at == 6000 else None
                cases.append({"from": origin, "to": target, "at": at, "gesture": gesture})
    errors = check_transitions(transition_page, cases)
    assert errors[:15] == [], f"{len(errors)} incoherencias"


# ---------- Ambiente de la franja panorámica (ladron-ambiente.js) ----------

DECORADO = UI / "ladron-decorado.js"
AMBIENTE = UI / "ladron-ambiente.js"

AMBIENT_HELPERS = """
/* Azar sembrado (mulberry32) para que cada prueba se repita igual. */
window.__seeded = (seed) => () => {
  let a = (seed += 0x6D2B79F5);
  a = Math.imul(a ^ (a >>> 15), a | 1);
  a ^= a + Math.imul(a ^ (a >>> 7), a | 61);
  return ((a ^ (a >>> 14)) >>> 0) / 4294967296;
};
window.__input = (now, iso, W, extra) => Object.assign({ now, date: new Date(iso), W, working: false, thiefMoving: false }, extra || {});
/* Simula `minutes` minutos a pasos de 5 s y devuelve el nombre de cada suceso que llegó a empezar. */
window.__simulate = (iso, minutes, extra, seed) => {
  const ambient = LadronAmbiente.create({ random: __seeded(seed || 7) });
  const start = new Date(iso).getTime();
  const seen = new Set();
  for (let t = 0; t <= minutes * 60000; t += 5000) {
    ambient.update(__input(t, start + t, 517, extra));
    ambient.active().forEach((ev) => seen.add(ev.name));
  }
  return [...seen];
};
"""


@pytest.fixture
def ambient_page(browser):
    page = browser.new_page()
    for path in (ATREZO, DECORADO, AMBIENTE):
        page.add_script_tag(path=str(path))
    page.add_script_tag(content=AMBIENT_HELPERS)
    yield page
    page.close()


def test_hour_bands_are_fixed_by_local_hour(ambient_page):
    bands = ambient_page.evaluate("[...Array(24).keys()].map((h) => LadronAmbiente.bandFor(h))")

    night, dawn, day, dusk = range(0, 6), range(6, 8), range(8, 19), range(19, 21)
    assert [bands[h] for h in night] == ["noche"] * 6
    assert [bands[h] for h in dawn] == ["intermedia"] * 2
    assert [bands[h] for h in day] == ["dia"] * 11
    assert [bands[h] for h in dusk] == ["intermedia"] * 2
    assert bands[21:] == ["noche"] * 3


@pytest.mark.parametrize("iso, frame", [
    ("2024-01-11T11:57:00Z", 0),  # luna nueva
    ("2024-01-18T03:52:00Z", 2),  # cuarto creciente
    ("2024-01-25T17:54:00Z", 4),  # luna llena
    ("2024-02-02T23:18:00Z", 6),  # cuarto menguante
])
def test_moon_phase_follows_the_real_calendar(ambient_page, iso, frame):
    assert ambient_page.evaluate("(iso) => LadronAmbiente.moonFrame(new Date(iso))", iso) == frame


@pytest.mark.parametrize("iso, festive", [
    ("2026-12-31T23:30:00", True),
    ("2027-01-01T02:00:00", True),
    ("2026-06-23T23:30:00", True),
    ("2026-12-31T12:00:00", False),
    ("2026-03-10T23:30:00", False),
])
def test_festive_nights(ambient_page, iso, festive):
    assert ambient_page.evaluate("(iso) => LadronAmbiente.festiveNight(new Date(iso))", iso) is festive


def test_fireworks_always_on_new_years_eve_and_never_by_day(ambient_page):
    assert "fuegos" in ambient_page.evaluate("__simulate('2026-12-31T23:30:00', 2)")
    assert "fuegos" not in ambient_page.evaluate("__simulate('2026-12-31T12:00:00', 120)")


def test_police_only_peeks_with_work_running(ambient_page):
    idle = ambient_page.evaluate("__simulate('2026-11-20T12:00:00', 60, {working: false})")
    working = ambient_page.evaluate("__simulate('2026-11-20T12:00:00', 60, {working: true})")

    assert "policia" not in idle
    assert "policia" in working


def test_two_events_never_share_a_place(ambient_page):
    clash = ambient_page.evaluate("""() => {
      const ambient = LadronAmbiente.create({ random: __seeded(3) });
      const start = new Date('2026-11-20T22:00:00').getTime();
      for (let t = 0; t <= 6 * 3600000; t += 5000) {
        ambient.update(__input(t, start + t, 517, { working: true }));
        const names = ambient.active().map((ev) => ev.name);
        const sky = names.filter((n) => ['avion', 'pajaros', 'fugaz', 'globo', 'fuegos', 'helicoptero'].includes(n));
        const portrait = names.filter((n) => ['mosca', 'ojos'].includes(n));
        if (sky.length > 1 || portrait.length > 1) return names;
      }
      return null;
    }""")

    assert clash is None


@pytest.mark.parametrize("W", [336, 338, 418, 525, 640])
def test_no_event_paints_over_the_text_zone(ambient_page, W):
    painted = ambient_page.evaluate("""(W) => {
      const iso = { noche: '2026-12-31T23:30:00', dia: '2026-11-20T12:00:00' };
      const left = (ambient, input) => {
        const canvas = document.createElement('canvas');
        canvas.width = W; canvas.height = LadronAmbiente.HEIGHT;
        ambient.draw(canvas.getContext('2d'), input);
        return Array.from(canvas.getContext('2d').getImageData(0, 0, 122, LadronAmbiente.HEIGHT).data).join();
      };
      const bad = [];
      for (const name of LadronAmbiente.EVENTS) {
        for (const when of Object.values(iso)) {
          const ambient = LadronAmbiente.create({ random: __seeded(11) });
          const empty = LadronAmbiente.create({ random: __seeded(11) });
          const first = __input(0, when, W, { working: true });
          const ev = ambient.trigger(name, first);
          if (!ev) continue; // su pieza no cabe a este W
          const span = Math.min(ev.duration || 60000, 60000);
          for (let k = 0; k <= 12; k += 1) {
            const input = __input(span * k / 12, new Date(when).getTime() + span * k / 12, W, { working: true });
            if (left(ambient, input) !== left(empty, input)) bad.push(name + '@' + k);
          }
        }
      }
      return bad;
    }""", W)

    assert painted == []


def test_trigger_names_unknown_events(ambient_page):
    message = ambient_page.evaluate("""() => {
      try { LadronAmbiente.create({ random: Math.random }).trigger('dragon', __input(0, '2026-11-20T12:00:00', 517)); }
      catch (error) { return error.message; }
    }""")

    assert "dragon" in message and "policia" in message


def test_width_is_a_third_of_the_space_within_limits(ambient_page):
    widths = ambient_page.evaluate("[900, 1014, 1254, 1575, 3000].map((px) => LadronAmbiente.widthFor(px))")

    assert widths == [336, 338, 418, 525, 640]


def test_every_width_fits_the_pieces_without_overlap(ambient_page):
    """De 1 en 1 lógico: piezas (con lo que ocupan al animarse) entre la jamba y el
    ventanal, con sus huecos mínimos, y quitadas en orden: velador, reloj, grupo."""
    bad = ambient_page.evaluate("""() => {
      const D = LadronDecorado.layout.decor, bad = [];
      for (let W = LadronAmbiente.MIN_W; W <= LadronAmbiente.MAX_W; W += 1) {
        const L = LadronAmbiente.layoutFor(W);
        const spans = [];
        if (L.grupo !== null) spans.push([L.grupo, L.velador !== null ? L.velador + D.velador.span[1] : L.grupo + D.cuadro.span[1]]);
        if (L.reloj !== null) spans.push([L.reloj, L.reloj + D.reloj.span[1]]);
        let limit = D.x0 + D.firstGap;
        for (const [a, b] of spans) {
          if (a < limit) bad.push(W + ': pieza en ' + a + ', mínimo ' + limit);
          limit = b + D.gap;
        }
        if (spans.length && limit > L.windowX) bad.push(W + ': pisa el ventanal');
        if (L.velador !== null && (L.grupo === null || L.reloj === null)) bad.push(W + ': velador sin grupo o reloj');
        if (L.reloj !== null && L.grupo === null) bad.push(W + ': reloj sin grupo');
        if (L.hole !== null && L.hole + 3 + 7 > L.roomX1) bad.push(W + ': el ratón se corta');
        if (L.windowX < D.x0 || L.windowX + 80 !== L.sceneX + 26) bad.push(W + ': ventanal fuera de sitio');
        if (L.police !== (L.windowX - D.x0 >= D.firstGap)) bad.push(W + ': policía');
      }
      return bad;
    }""")

    assert bad == []


def test_pieces_go_in_order_as_the_strip_narrows(ambient_page):
    kept = ambient_page.evaluate("""() => [336, 338, 348, 375, 376, 390, 391, 408, 409, 640].map((W) => {
      const L = LadronAmbiente.layoutFor(W);
      return [W, L.police, L.grupo !== null, L.reloj !== null, L.velador !== null];
    })""")

    assert kept == [
        [336, False, False, False, False],
        [338, False, False, False, False],
        [348, True, False, False, False],
        [375, True, False, False, False],
        [376, True, True, False, False],
        [390, True, True, False, False],
        [391, True, True, True, False],
        [408, True, True, True, False],
        [409, True, True, True, True],
        [640, True, True, True, True],
    ]


def test_events_without_their_piece_never_start(ambient_page):
    result = ambient_page.evaluate("""() => {
      const ambient = LadronAmbiente.create({ random: __seeded(5) });
      const input = __input(0, '2026-11-20T23:00:00', 338, { working: true });
      const refused = ['policia', 'mosca', 'ojos', 'gato', 'polilla', 'corriente', 'raton', 'campanada']
        .filter((name) => ambient.trigger(name, input) === null);
      return { refused, sky: ambient.trigger('avion', input) !== null };
    }""")
    seen = ambient_page.evaluate("""() => {
      const ambient = LadronAmbiente.create({ random: __seeded(9) });
      const start = new Date('2026-11-20T22:00:00').getTime(), seen = new Set();
      for (let t = 0; t <= 3 * 3600000; t += 5000) {
        ambient.update(__input(t, start + t, 338, { working: true }));
        ambient.active().forEach((ev) => seen.add(ev.name));
      }
      return [...seen];
    }""")

    assert len(result["refused"]) == 8 and result["sky"]
    assert not set(seen) & {"policia", "mosca", "ojos", "gato", "polilla", "corriente", "raton", "campanada"}


ROOM_EVENTS = ["policia", "mosca", "ojos", "gato", "polilla", "corriente", "raton", "campanada"]


def test_room_events_never_cover_the_window_or_the_text_at_any_width(ambient_page):
    """De 1 en 1 lógico, cada suceso del salón a lo largo de su duración: ni un
    píxel suyo en el texto (x < 122) ni sobre el ventanal."""
    bad = ambient_page.evaluate("""(names) => {
      const H = LadronAmbiente.HEIGHT, bad = [];
      const when = '2026-11-20T23:00:00', t0 = new Date(when).getTime();
      const canvas = document.createElement('canvas');
      const ctx = canvas.getContext('2d', { willReadFrequently: true });
      canvas.height = H;
      /* Texto (x < 122) y ventanal, como enteros de 32 bits por píxel. */
      const regions = (W, ambient, input) => {
        ctx.clearRect(0, 0, canvas.width, H);
        ambient.draw(ctx, input);
        const L = LadronAmbiente.layoutFor(W);
        return [new Uint32Array(ctx.getImageData(0, 0, 122, H).data.buffer),
          new Uint32Array(ctx.getImageData(L.windowX, 6, 80, 32).data.buffer)];
      };
      const same = (a, b) => a.every((part, i) => part.every((v, j) => v === b[i][j]));
      for (let W = LadronAmbiente.MIN_W; W <= LadronAmbiente.MAX_W; W += 1) {
        canvas.width = W;
        for (const name of names) {
          const ambient = LadronAmbiente.create({ random: __seeded(11) });
          const empty = LadronAmbiente.create({ random: __seeded(11) });
          const ev = ambient.trigger(name, __input(0, when, W, { working: true }));
          if (!ev) continue;
          const span = Math.min(ev.duration, 60000);
          for (let k = 0; k <= 12; k += 1) {
            const now = span * k / 12;
            const input = __input(now, t0 + now, W, { working: true });
            if (!same(regions(W, ambient, input), regions(W, empty, input))) { bad.push(name + '@' + W + '/' + k); break; }
          }
        }
      }
      return bad;
    }""", ROOM_EVENTS)

    assert bad == []


@pytest.mark.parametrize("viewport", [{"width": 1040, "height": 844}, {"width": 1600, "height": 1000}])
def test_clicking_the_thief_in_the_panoramic_strip_waves_his_hat(browser, viewport):
    context, page, problems = open_view(browser, viewport=viewport)
    wrap_thief_draws(page)
    width = page.evaluate("document.querySelector('#thief').width")
    page.wait_for_timeout(400)
    box = page.locator("#thief").bounding_box()
    # El mismo punto que en la escena suelta (104, 35): la escena va pegada a la derecha de la franja.
    x = box["x"] + (104 + width - 160) * box["width"] / width
    y = box["y"] + 35 * box["height"] / 48
    page.mouse.click(x, y)
    page.wait_for_timeout(700)

    assert "saludo" in page.evaluate("window.__thiefGestures")
    context.close()
    assert problems == []


@pytest.mark.parametrize("scale", [1, 1.5, 2])
def test_the_strip_shows_the_whole_scene_on_hidpi_screens(browser, scale):
    """Con escala de Windows > 100 % la escena duplica su lienzo; antes se copiaba solo
    su cuarto superior izquierdo y la caja fuerte salía ampliada y sin ladrón."""
    context, page, problems = open_view(browser, viewport={"width": 1600, "height": 1000}, scale=scale)
    page.wait_for_timeout(300)
    mismatch = page.evaluate("""() => {
      const W = thief.width, crop = LadronDecorado.layout.sceneCropX;
      const ref = document.createElement('canvas');
      ref.width = 160; ref.height = 48;
      const rctx = ref.getContext('2d');
      rctx.imageSmoothingEnabled = false;
      rctx.drawImage(thief.scene, 0, 0, thief.scene.width, thief.scene.height, 0, 0, 160, 48);
      const want = rctx.getImageData(crop, 0, 160 - crop, 48).data;
      const got = thief.ctx.getImageData(W - 160 + crop, 0, 160 - crop, 48).data;
      let bad = 0;
      for (let i = 0; i < want.length; i += 4) {
        if (want[i + 3] === 255 && (want[i] !== got[i] || want[i + 1] !== got[i + 1] || want[i + 2] !== got[i + 2])) bad += 1;
      }
      return bad;
    }""")
    context.close()

    assert mismatch == 0
    assert problems == []


def test_ambient_clears_what_the_previous_frame_left_on_the_bare_wall(ambient_page):
    """La pared es transparente: sin borrar, el ladrón de antes quedaba como estela."""
    stale = ambient_page.evaluate("""() => {
      const W = 517;
      const canvas = document.createElement('canvas');
      canvas.width = W; canvas.height = LadronAmbiente.HEIGHT;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#ff00ff';
      ctx.fillRect(0, 0, W, LadronAmbiente.HEIGHT);
      const ambient = LadronAmbiente.create({ random: __seeded(3) });
      const input = __input(0, '2026-11-21T12:00:00', W);
      ambient.update(input);
      ambient.draw(ctx, input);
      const data = ctx.getImageData(0, 0, W, LadronAmbiente.HEIGHT).data;
      let count = 0;
      for (let i = 0; i < data.length; i += 4) {
        if (data[i] === 255 && data[i + 1] === 0 && data[i + 2] === 255 && data[i + 3] === 255) count += 1;
      }
      return count;
    }""")

    assert stale == 0


def test_resizing_the_window_repaints_the_band_at_once(browser):
    context, page, problems = open_view(browser, viewport={"width": 1600, "height": 1000})
    page.wait_for_timeout(300)
    page.set_viewport_size({"width": 1300, "height": 1000})
    page.wait_for_function("document.querySelector('#thief').width < 500")
    painted = page.evaluate("""() => new Promise((done) => requestAnimationFrame(() => {
      const canvas = document.querySelector('#thief');
      const data = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
      let opaque = 0;
      for (let i = 3; i < data.length; i += 4) if (data[i] === 255) opaque += 1;
      done(opaque);
    }))""")
    context.close()

    assert painted > 0
    assert problems == []


# ---------- Caída del disco: trabajo que convierte sin haber sacado nada ----------

def test_short_video_converts_with_a_disc_from_the_sky(page):
    """Vídeo tan corto que pasa a convertir sin llegar a bajar: params.drop."""
    create(page)
    update(page, signal(0, jobState="running", kind="video", format="video"))
    assert update(page, signal(2500, jobState="running", kind="video", format="video",
                               phases={"bajando": 1}))["scene"] == "abriendo"
    frame = update(page, signal(3000, jobState="running", kind="video", format="video",
                                phases={"convirtiendo": 1}))
    assert frame["scene"] == "convirtiendo"
    assert frame["params"]["drop"] is True


def test_conversion_after_downloading_has_no_drop(page):
    create(page)
    update(page, signal(0, jobState="running", kind="video", format="video"))
    update(page, signal(2500, jobState="running", kind="video", format="video", phases={"bajando": 1}))
    assert update(page, signal(6000, jobState="running", kind="video", format="video",
                               phases={"bajando": 1}))["scene"] == "bajando"
    frame = update(page, signal(9000, jobState="running", kind="video", format="video",
                                phases={"convirtiendo": 1}))
    assert frame["scene"] == "convirtiendo"
    assert frame["params"]["drop"] is False


def test_drop_happens_once_and_each_job_starts_again(page):
    create(page)
    running = {"jobState": "running", "kind": "video", "format": "video"}
    update(page, signal(0, **running))
    assert update(page, signal(3000, **running, phases={"convirtiendo": 1}))["params"]["drop"] is True
    # Otro elemento del mismo trabajo que vuelve a convertir: ya tiene el disco.
    update(page, signal(4000, **running))
    assert update(page, signal(5000, **running, phases={"convirtiendo": 1}))["params"]["drop"] is False
    # Trabajo nuevo: vuelve a caer.
    update(page, signal(6000, jobState="finished", kind="video", format="video"))
    update(page, signal(20000, **running))
    assert update(page, signal(23000, **running, phases={"convirtiendo": 1}))["params"]["drop"] is True


def find_disc(page, calls, format):
    return page.evaluate(
        "([calls, format]) => window.__findCalls(calls, LadronAtrezo.sprites['vinilo.mano'], false, format)",
        [calls, format],
    )


@pytest.mark.parametrize("kind, format", [("video", "video"), ("music", "mp3")])
def test_drop_paints_the_disc_falling_onto_the_machine(scene_page, kind, format):
    page = scene_page
    frame = recording_frame("convirtiendo", params={"kind": kind, "format": format, "drop": True})
    heights = []
    for now in (250, 450, 600):
        found = find_disc(page, record_calls(page, frame, now), format)
        assert len(found) == 1, now
        heights.append(found[0]["bottom"])
    assert heights == sorted(heights) and heights[0] < heights[-1]
    assert heights[-1] <= 45 - 12  # cae sobre la máquina, no en el suelo
    calls = record_calls(page, frame, 1000)
    assert [item["bottom"] for item in find_disc(page, calls, format)] == [45 - 13]  # posado en la máquina
    assert page.evaluate("LadronEscena.pose().sprite") == "frotar_manos"
    calls = record_calls(page, frame, 2000)
    assert find_disc(page, calls, format) == []
    assert page.evaluate("LadronEscena.pose().sprite") == ("moviola" if kind == "video" else "prensa")


def test_without_drop_the_machine_works_from_the_start(scene_page):
    page = scene_page
    frame = recording_frame("convirtiendo", params={"kind": "video", "format": "video"})
    calls = record_calls(page, frame, 300)
    assert find_disc(page, calls, "video") == []
    assert page.evaluate("LadronEscena.pose().sprite") == "moviola"


@pytest.mark.parametrize("kind", ["video", "music"])
def test_drop_transition_is_continuous(transition_page, kind):
    """De «abriendo» a medias (o de «leyendo») a convertir con el disco cayendo."""
    params = {"kind": kind, "format": "video" if kind == "video" else "mp3", "drop": True}
    errors = check_transitions(transition_page, [
        {"from": ["abriendo", "base"], "to": ["convirtiendo", "base"], "at": 1000, "params": params},
        {"from": ["abriendo", "base"], "to": ["convirtiendo", "base"], "at": 2100, "params": params},
        {"from": ["leyendo", "base"], "to": ["convirtiendo", "base"], "at": 3000, "params": params},
    ])
    assert errors == []
