"""Capturas del README: la vista real con datos de ejemplo y un GIF del ladrón.

Uso, desde app/:
    python tools/hacer_capturas.py

Exige playwright (con Edge o su Chromium) y Pillow. Reutiliza las escenas de
`tests/test_vista.py`, así que las capturas enseñan lo mismo que prueban las
pruebas. No usa red: la vista corre con la Api falsa de las pruebas.
"""

import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from tests import test_vista as vista  # noqa: E402

DOCS = ROOT.parent / "docs"
OUT = DOCS / "screenshots"
GIF_OUT = DOCS / "assets" / "ladron.gif"
VIEWPORT = {"width": 1360, "height": 1000}
SCALE = 2  # píxeles por píxel CSS de las capturas: el texto se lee al ampliarlas
THIEF_SETTLE_MS = 1800  # deja que el ladrón llegue a su escena antes de capturar

SESSIONS = [
    {"key": "youtube", "label": "YouTube", "active": True},
    {"key": "x", "label": "X", "active": True},
]

VIDEO_LOGS = [
    vista.log("18:02:13", "joseante", "info", "Título: Sasha - Airdrawndagger (Full Album)."),
    vista.log("18:03:02", "yt-dlp", "ok", "Descarga terminada: 880 MB en 0:49."),
    vista.log("18:03:03", "ffmpeg", "info", "Convirtiendo a H.264 con NVIDIA NVENC."),
]
LIVE = vista.SCENES["album-en-vivo"]
LIVE_LOGS = [event for event in LIVE if event["type"] == "log"]

# Nombre del fichero -> eventos de la vista y botón que se pulsa después. Todas cuentan
# la misma descarga; los diálogos se abren sobre ella.
SHOTS = {
    "01-disco-en-curso": (LIVE, None),
    "02-revision": ([*LIVE, vista.dialog("review", vista.REVIEW_DATA)], None),
    "03-disco-terminado": ([*LIVE_LOGS, *vista.SCENES["final-ok"]], None),
    "04-video": ([*vista.SCENES["video-convirtiendo"], *VIDEO_LOGS], None),
    "05-fuentes": (LIVE, "#toggle-options"),
}

# Página del ladrón: simulación, segundo de inicio y fotogramas del GIF.
GIF_SIM = "Un álbum en FLAC"
GIF_FROM_S = 11
GIF_FRAMES = 64  # 8 s a 8 fps
GIF_FRAME_MS = 125


def view_page(browser):
    context = browser.new_context(viewport=VIEWPORT, device_scale_factor=SCALE)
    page = context.new_page()
    snapshot = {**vista.real_snapshot(), "sessions": SESSIONS, "log": []}
    page.add_init_script(vista.FAKE_API % json.dumps(snapshot))
    page.goto(vista.INDEX_URL)
    page.wait_for_function("window.__calls.length > 0 && document.body.dataset.job !== undefined")
    page.evaluate("document.fonts.ready.then(() => true)")
    return context, page


def shoot_view(browser):
    for name, (events, button) in SHOTS.items():
        context, page = view_page(browser)
        vista.apply(page, events)
        if button:
            page.click(button)
            page.mouse.move(0, 0)
        vista.settle(page)
        page.wait_for_timeout(THIEF_SETTLE_MS)
        page.screenshot(path=str(OUT / f"{name}.png"))
        context.close()
        print(f"{name}.png")


def shoot_thief_gif(browser):
    page_url = (ROOT / "web" / "ladron" / "index.html").as_uri()
    context = browser.new_context(viewport={"width": 1340, "height": 900})
    page = context.new_page()
    page.goto(page_url)
    page.evaluate("document.fonts.ready.then(() => true)")
    page.get_by_role("button", name=GIF_SIM).click()
    page.click("#pause")
    for _ in range(GIF_FROM_S * 1000 // GIF_FRAME_MS):
        page.click("#step")
    canvas = page.locator("#pano")
    # A la izquierda de la habitación la app pone su texto: en el GIF sobra.
    frames = []
    for _ in range(GIF_FRAMES):
        page.click("#step")
        page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")
        shot = Image.open(io.BytesIO(canvas.screenshot())).convert("RGB")
        frames.append(shot)
    context.close()
    palette = [frame.quantize(colors=64, method=Image.Quantize.MEDIANCUT) for frame in frames]
    palette[0].save(GIF_OUT, save_all=True, append_images=palette[1:], duration=GIF_FRAME_MS, loop=0, optimize=True)
    print(f"ladron.gif ({len(frames)} fotogramas)")


def main():
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="msedge", headless=True)
        try:
            shoot_view(browser)
            shoot_thief_gif(browser)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
