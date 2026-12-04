"""Capturas del README: la vista real con datos de ejemplo y un GIF del ladrón.

Uso, desde la raíz del repositorio:
    python img/hacer_capturas.py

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

OUT = Path(__file__).resolve().parent
VIEWPORT = {"width": 1360, "height": 1100}
SCALE = 1  # píxeles por píxel CSS de las capturas
THIEF_SETTLE_MS = 1800  # deja que el ladrón llegue a su escena antes de capturar

TWEET = "https://x.com/alguien/status/1800000000000000000"
SESSIONS = [
    {"key": "youtube", "label": "YouTube", "active": True},
    {"key": "x", "label": "X", "active": True},
    {"key": "instagram", "label": "Instagram", "active": False},
]

# nombre del fichero -> eventos de la vista
SHOTS = {
    "album": vista.SCENES["album-en-vivo"],
    "video": vista.SCENES["video-convirtiendo"],
    "final": vista.SCENES["final-ok"],
    "revisar": vista.SCENES["dialogo-revisar"],
    "bienvenida": vista.SCENES["bienvenida"],
    "tuit": vista.idle(
        "video",
        vista.option("url", TWEET),
        vista.link(TWEET, site="X", title="Un post con cuatro vídeos", count=4, is_list=True, list_kind="post"),
    ),
}

# Página del ladrón: simulación, segundo de inicio y fotogramas del GIF.
GIF_SIM = "Un álbum en FLAC"
GIF_FROM_S = 11
GIF_FRAMES = 64  # 8 s a 8 fps
GIF_FRAME_MS = 125


def view_page(browser):
    context = browser.new_context(viewport=VIEWPORT, device_scale_factor=SCALE)
    page = context.new_page()
    snapshot = {**vista.real_snapshot(), "sessions": SESSIONS}
    page.add_init_script(vista.FAKE_API % json.dumps(snapshot))
    page.goto(vista.INDEX_URL)
    page.wait_for_function("window.__calls.length > 0 && document.body.dataset.job !== undefined")
    page.evaluate("document.fonts.ready.then(() => true)")
    return context, page


def shoot_view(browser):
    for name, events in SHOTS.items():
        context, page = view_page(browser)
        vista.apply(page, events)
        vista.settle(page)
        page.wait_for_timeout(THIEF_SETTLE_MS)
        page.screenshot(path=str(OUT / f"{name}.png"))
        context.close()
        print(f"{name}.png")
    context, page = view_page(browser)
    vista.apply(page, vista.idle("video"))
    page.locator("#btn-login").click()
    vista.settle(page)
    page.screenshot(path=str(OUT / "sesiones.png"))
    context.close()
    print("sesiones.png")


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
    left = page.evaluate("LadronDecorado.layout.text.x1 + 1")
    scale = page.evaluate("document.getElementById('pano').getBoundingClientRect().width / document.getElementById('pano').width")
    frames = []
    for _ in range(GIF_FRAMES):
        page.click("#step")
        page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")
        shot = Image.open(io.BytesIO(canvas.screenshot())).convert("RGB")
        frames.append(shot.crop((round(left * scale), 0, shot.width, shot.height)))
    context.close()
    palette = [frame.quantize(colors=64, method=Image.Quantize.MEDIANCUT) for frame in frames]
    palette[0].save(OUT / "ladron.gif", save_all=True, append_images=palette[1:], duration=GIF_FRAME_MS, loop=0, optimize=True)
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
