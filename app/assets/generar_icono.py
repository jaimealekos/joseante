"""Regenera assets/icono.ico desde los SVG, sin abrir ventanas.

Cada tamaño se rasteriza con Edge headless en un múltiplo entero de su retícula, para
que no haya píxeles a medias: 16 sale de icono-16.svg; 48, de icono-48.svg; 32, 64, 128 y 256, de
icono.svg. Requiere playwright y Pillow, solo para regenerar: el programa no los usa.

Uso: python assets/generar_icono.py [carpeta para guardar además cada PNG]
"""

import base64
import io
import pathlib
import sys

from PIL import Image
from playwright.sync_api import sync_playwright

ASSETS = pathlib.Path(__file__).resolve().parent
SOURCES = {16: "icono-16.svg", 32: "icono.svg", 48: "icono-48.svg", 64: "icono.svg", 128: "icono.svg", 256: "icono.svg"}
VIEWPORT = {"width": 300, "height": 300}  # mayor que el icono más grande
PAGE = '<!doctype html><body style="margin:0;background:transparent"><img src="data:image/svg+xml;base64,{svg}" width="{size}" height="{size}" style="display:block">'


def rasterize(page, source: str, size: int) -> Image.Image:
    """Devuelve el SVG pintado a `size` x `size` con su transparencia."""
    svg = base64.b64encode((ASSETS / source).read_bytes()).decode("ascii")
    page.set_content(PAGE.format(svg=svg, size=size))
    page.wait_for_function("document.images[0].complete")
    clip = {"x": 0, "y": 0, "width": size, "height": size}
    return Image.open(io.BytesIO(page.screenshot(omit_background=True, clip=clip))).convert("RGBA")


def main() -> None:
    out = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else None
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport=VIEWPORT)
        images = {size: rasterize(page, source, size) for size, source in SOURCES.items()}
        browser.close()
    if out:
        out.mkdir(parents=True, exist_ok=True)
        for size, image in images.items():
            image.save(out / f"icono-{size}.png")
    largest = images[256]
    others = [image for size, image in images.items() if size != 256]
    largest.save(ASSETS / "icono.ico", format="ICO", sizes=[(s, s) for s in SOURCES], append_images=others)


if __name__ == "__main__":
    main()
