"""Presentación del programa: textos del README y letrero, según el código."""

import re
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import pytest

from joseante import about
from tools import generar_letrero

REPO = Path(__file__).resolve().parents[2]
README = REPO / "README.md"
SIGNS = ["wordmark.svg", "wordmark-dark.svg"]


def readme_text(mark: str) -> str:
    """Texto entre las marcas del README, sin su maquetación."""
    text = re.search(rf"<!-- {mark} -->([\s\S]*?)<!-- /{mark} -->", README.read_text(encoding="utf-8"))[1]
    if mark == "DESARROLLO_PROGRAMA":
        text = re.sub(r"<br/?><br/?>", ". ", text) + "."
    return re.sub(r"<br/?>|&nbsp;", " ", text)


@pytest.mark.parametrize("mark, limit", [("SINOPSIS_PROGRAMA", 80), ("DESARROLLO_PROGRAMA", 350)])
def test_the_readme_has_the_texts_of_the_code(mark, limit):
    assert readme_text(mark) == getattr(about, mark)
    assert len(getattr(about, mark)) <= limit


def test_the_generated_signs_are_up_to_date():
    for path, text in generar_letrero.outputs().items():
        assert path.read_text(encoding="utf-8") == text, f"{path.name}: ejecuta python tools/generar_letrero.py"


@pytest.mark.parametrize("name", SIGNS)
def test_the_sign_has_the_common_canvas_and_prefixed_names(name):
    text = (REPO / "docs" / "assets" / name).read_text(encoding="utf-8")
    root = ElementTree.fromstring(text)
    x, y, width, height = root.get("viewBox").split()
    assert (x, y, height) == ("0", "-1000", "1300")
    assert int(width) <= 10000 and root.get("width") == width and root.get("height") == height
    assert all(found.startswith("joseante-") for found in re.findall(r'@keyframes ([\w-]+)|class="([\w-]+)"', text) for found in found if found)
    assert "url(" not in text and "href" not in text and " id=" not in text
    assert "prefers-reduced-motion:reduce" in text
    assert "var(--wordmark-start,1000ms) var(--wordmark-repeat,infinite)" in text


def test_the_changelog_starts_with_the_version_of_the_code():
    changelog = (REPO / "docs" / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## ([\d.]+)", changelog, re.M)[1] == about.VERSION
