"""Copia a web/ladron lo que la página del ladrón necesita de assets/ui.

La página se sirve tal cual (GitHub Pages o subiendo la carpeta web/ladron
a cualquier web): no puede leer fuera de su carpeta, así que lleva
copia de los dibujos, la animación y la fuente. deploy.ps1 lo ejecuta en cada
despliegue y tests/test_pagina_ladron.py comprueba que las copias no se quedan
atrás.
"""

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "assets" / "ui"
PAGE = Path(__file__).resolve().parent

# (origen relativo a assets/ui, destino relativo a web/ladron)
FILES = [
    *[(f"ladron-{name}.js", f"js/ladron-{name}.js")
      for name in ("personaje", "atrezo", "director", "escena", "decorado", "ambiente")],
    ("fonts/iosevka-latin-400-normal.woff2", "fonts/iosevka-latin-400-normal.woff2"),
    ("fonts/iosevka-latin-600-normal.woff2", "fonts/iosevka-latin-600-normal.woff2"),
    ("fonts/OFL-iosevka.txt", "fonts/OFL-iosevka.txt"),
]


def main() -> int:
    for source, target in FILES:
        origin = UI / source
        if not origin.is_file():
            print(f"Falta {origin}: ¿se ha movido o renombrado?", file=sys.stderr)
            return 1
        destination = PAGE / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(origin, destination)
    print(f"Página del ladrón al día: {len(FILES)} ficheros en {PAGE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
