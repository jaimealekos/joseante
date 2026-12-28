"""La página pública del ladrón (web/ladron) va al día con la escena real."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "web" / "ladron"


def test_copies_match_the_scene_of_the_app():
    import importlib.util

    spec = importlib.util.spec_from_file_location("actualizar", PAGE / "actualizar.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    stale = [
        target
        for source, target in module.FILES
        if not (PAGE / target).is_file()
        or (PAGE / target).read_bytes() != (ROOT / "assets" / "ui" / source).read_bytes()
    ]
    assert stale == [], f"Ejecuta python web/ladron/actualizar.py; desfasados: {stale}"


def test_page_only_loads_files_it_carries():
    html = (PAGE / "index.html").read_text(encoding="utf-8")
    local = re.findall(r'(?:src|url\()\s*=?\s*"([^":]+?)"', html)
    assert local, "la página debería cargar sus scripts y fuentes"
    assert [path for path in local if not (PAGE / path).is_file()] == []
