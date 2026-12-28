"""Genera el letrero de joseante: letra propia dibujada píxel a píxel y su escena.

Uso, desde app/:
    python tools/generar_letrero.py

Escribe `assets/ui/letrero.js` (cabecera y «Acerca de») y los dos SVG del
README, `../docs/assets/wordmark.svg` (día) y `wordmark-dark.svg` (noche).
Los tres llevan el mismo dibujo. La escena: el ladrón entra de puntillas, se
lleva rodando el disco que hace de «o» y cae otro del cielo.
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPRITES = ROOT / "assets" / "ui" / "ladron-personaje.js"
APP_OUT = ROOT / "assets" / "ui" / "letrero.js"
README_OUT = ROOT.parent / "docs" / "assets"

NAME = "joseante"

# Lienzo común de los letreros: `0 -1000 <ancho> 1300`. Con 50 unidades por
# píxel hay 20 filas sobre la línea base y 6 debajo.
UNIT = 50
GAP = 2  # columnas entre letras; la sombra ocupa la primera

# Cada letra: fila de su primera línea respecto a la base (negativa = encima) y dibujo.
LETTERS = {
    "j": (-17, """
...##..
..####.
..####.
...##..
.......
.......
######.
..####.
..####.
..####.
..####.
..####.
..####.
..####.
..####.
..####.
..####.
..####.
..####.
#..###.
##.###.
#####..
"""),
    "s": (-11, """
..#####.#
.##...###
###....##
####....#
#######..
.########
...######
#....####
##....###
###...##.
#.#####..
"""),
    "e": (-11, """
...####...
.###..###.
.###..####
####..####
##########
####......
####......
####.....#
.####...##
.########.
...#####..
"""),
    "a": (-11, """
..######...
.##..####..
####..####.
####..####.
.##...####.
...#######.
.####.####.
####..####.
####..####.
####.#####.
.####..####
"""),
    "n": (-11, """
#####.####..
.###########
.#####..####
.####...####
.####...####
.####...####
.####...####
.####...####
.####...####
.####...####
######.#####
"""),
    "t": (-16, """
....#...
...##...
..###...
.####...
.####...
########
.####...
.####...
.####...
.####...
.####...
.####...
.####...
.####..#
.#######
..####..
"""),
}

# El disco que hace de «o»: borde, surcos con dos brillos y galleta con agujero.
DISC_TOP = -12
DISC = """
....RRRRR....
..RRVVVVVRR..
.RVVHHVVVVVR.
.RVHHVSSVVVR.
RVVHVLLLVSVVR
RVVVLLLLLVSVR
RVSVLLKLLVSVR
RVSVLLLLLVVVR
RVVSVLLLVHVVR
.RVVVSSVHHVR.
.RVVVVVHHVVR.
..RRVVVVVRR..
....RRRRR....
"""

THEMES = {
    "dark": {
        "cream": ("#F4F8EA", "#DDE8D4", "#A9BDA8"), "gold": ("#F4D588", "#E8BE56", "#CFA53E"),
        "shadow": "#2A6B47", "gold_shadow": "#7A5F22",
        "disc": {"R": "#CFA53E", "V": "#16201A", "S": "#2F4236", "H": "#82998A", "L": "#E8BE56", "K": "#060A07"},
    },
    "light": {
        "cream": ("#2C4A38", "#17261C", "#0B110D"), "gold": ("#D9A93A", "#B8851F", "#8F6614"),
        "shadow": "#8CCFA6", "gold_shadow": "#EBD39A",
        "disc": {"R": "#8F6614", "V": "#16201A", "S": "#2F4236", "H": "#82998A", "L": "#E8BE56", "K": "#060A07"},
    },
}

# --- Escena ---------------------------------------------------------------------
CYCLE_S = 13.0  # pasada y pausa; la pausa dura más del doble que la escena
SCENE_S = 4.2
FLOOR = 6  # filas bajo la base donde pisa el ladrón: camina por delante de las letras
SPRITE_W, SPRITE_H, SPRITE_AX = 28, 30, 11
STEP_S = 0.1


def grid(text: str) -> list[str]:
    rows = text.strip("\n").split("\n")
    assert len({len(row) for row in rows}) == 1, f"filas desiguales:\n{text}"
    return rows


def letter_cells(name: str, x0: int) -> dict[tuple[int, int], str]:
    """Celdas encendidas de una letra, con su tono: luz arriba y a la izquierda, sombra al otro lado."""
    top, text = LETTERS[name]
    on = {(x0 + x, top + y) for y, row in enumerate(grid(text)) for x, ch in enumerate(row) if ch == "#"}
    cells = {}
    for x, y in on:
        lit = (x - 1, y) not in on or (x, y - 1) not in on
        dark = (x + 1, y) not in on or (x, y + 1) not in on
        cells[x, y] = "light" if lit and not dark else "deep" if dark and not lit else "mid"
    return cells


def path(cells) -> str:
    """Trazo con un rectángulo por tramo horizontal de celdas."""
    out, todo = [], set(cells)
    for x, y in sorted(todo, key=lambda c: (c[1], c[0])):
        if (x - 1, y) in todo:
            continue
        end = x
        while (end + 1, y) in todo:
            end += 1
        out.append(f"M{x} {y}h{end - x + 1}v1h-{end - x + 1}z")
    return "".join(out)


def painted(colors: dict[tuple[int, int], str]) -> str:
    by_color: dict[str, list] = {}
    for cell, color in colors.items():
        by_color.setdefault(color, []).append(cell)
    return "".join(f'<path fill="{color}" d="{path(cells)}"/>' for color, cells in by_color.items())


def letter_svg(name: str, x0: int, theme: dict) -> str:
    cells = letter_cells(name, x0)
    kind = "gold" if name == "j" else "cream"
    tones = dict(zip(("light", "mid", "deep"), theme[kind]))
    shadow = {(x + 1, y + 1): theme["gold_shadow" if name == "j" else "shadow"] for x, y in cells}
    colors = {cell: color for cell, color in shadow.items() if cell not in cells}
    colors.update({cell: tones[tone] for cell, tone in cells.items()})
    return painted(colors)


def disc_svg(theme: dict) -> str:
    """Disco centrado en (0, 0) de su propio grupo, para poder girarlo."""
    return painted({(x, y): theme["disc"][ch] for y, row in enumerate(grid(DISC)) for x, ch in enumerate(row) if ch != "."})


def sprite(name: str) -> dict[tuple[int, int], str]:
    source = SPRITES.read_text(encoding="utf-8")
    palette = json.loads(re.search(r"palette: (\{.*?\})", source)[1])
    rows = re.findall(r'"([^"]+)"', re.search(rf'"{re.escape(name)}": \{{.*?rows: \[(.*?)\]', source, re.S)[1])
    return {(x, y): palette[ch] for y, row in enumerate(rows) for x, ch in enumerate(row) if palette[ch]}


def percent(seconds: float) -> str:
    return f"{seconds / CYCLE_S * 100:.3f}".rstrip("0").rstrip(".") + "%"


def held(name: str, frames: list[tuple[float, str]]) -> str:
    """`@keyframes` a saltos: cada valor se mantiene hasta el siguiente."""
    stops = "".join(f"{percent(at)}{{{value};animation-timing-function:step-end}}" for at, value in frames)
    return f"@keyframes joseante-{name}{{{stops}100%{{{frames[-1][1]}}}}}"


def layout() -> tuple[dict[int, int], int]:
    """Columna de cada letra del nombre y ancho total."""
    x, columns = 0, {}
    for index, name in enumerate(NAME):
        columns[index] = x
        x += len(grid(DISC if name == "o" else LETTERS[name][1])[0]) + GAP
    return columns, x - GAP + 1  # la sombra de la última letra


def times(start: float, end: float) -> list[float]:
    count = round((end - start) / STEP_S)
    return [start + index * STEP_S for index in range(count + 1)]


def walk(start: float, end: float, x0: float, x1: float) -> list[tuple[float, int]]:
    """Posición en columnas enteras a cada paso del reloj de la escena."""
    return [(at, round(x0 + (x1 - x0) * (at - start) / (end - start))) for at in times(start, end)]


def scene(disc_x: int) -> tuple[str, list[str]]:
    """Reglas CSS de la escena y sprites que usa, en orden de clase."""
    outside = -SPRITE_W
    behind = disc_x + 10 + SPRITE_AX  # a la derecha del disco, con las manos en el borde
    enter = walk(0, 1.3, outside, behind)
    push = walk(1.8, 3.0, 0, -(behind - outside))
    thief = [*enter, *((at, behind + dx) for at, dx in push)]
    tiptoe = [f"puntillas.{index}" for index in range(4)]
    rub = ["frotar_manos.0", "frotar_manos.1"]
    names = tiptoe + rub
    shown: list[tuple[float, str | None]] = [(at, tiptoe[int(at / 0.15) % 4]) for at, _ in enter[:-1]]
    shown += [(1.3 + index * 0.125, rub[index % 2]) for index in range(4)]
    shown += [(at, tiptoe[int(at / 0.15) % 4]) for at, _ in push[:-1]] + [(3.0, None)]

    # Cae otro disco y bota dos veces antes de quedarse quieto.
    fall = [(3.1, -26), (3.2, -23), (3.3, -17), (3.4, -9), (3.5, 0), (3.6, -4), (3.7, -5), (3.8, -3), (3.9, 0), (4.0, -1), (4.1, 0)]
    disc = [(0, "transform:translate(0,0)")]
    disc += [(at, f"transform:translate({dx}px,0)") for at, dx in push]
    disc += [(at, f"transform:translate(0,{dy}px)") for at, dy in fall]
    turns = [(0, 0)] + [(1.8 + index * 0.15, -90 * (index + 1)) for index in range(8)] + [(3.1, 0)]

    css = [
        held("disc", disc),
        held("spin", [(at, f"transform:rotate({angle}deg)") for at, angle in turns]),
        held("thief", [(at, f"transform:translate({x}px,0)") for at, x in thief]),
        held("turn", [(0, "transform:scaleX(1)"), (1.8, "transform:scaleX(-1)"), (3.0, "transform:scaleX(1)")]),
    ]
    for index, name in enumerate(names):
        frames = [(0.0, "opacity:0")] if shown[0][1] != name else []
        frames += [(at, f"opacity:{int(which == name)}") for at, which in shown if at > 0 or which == name]
        css.append(held(f"pose{index}", frames))
    return "".join(css), names


def wordmark(theme: dict) -> str:
    columns, width = layout()
    disc_x = columns[NAME.index("o")]
    keyframes, names = scene(disc_x)
    timing = f"{CYCLE_S:g}s linear var(--wordmark-start,1000ms) var(--wordmark-repeat,infinite)"
    moving = ["disc", "spin", "thief", "turn", *(f"pose{index}" for index in range(len(names)))]
    rules = "".join(f".joseante-{name}{{animation:joseante-{name} {timing}}}" for name in moving)
    rules += "[class^=joseante-pose]{opacity:0}"
    rules += "@media (prefers-reduced-motion:reduce){[class^=joseante-]{animation:none}}"
    letters = "".join(letter_svg(name, columns[index], theme) for index, name in enumerate(NAME) if name != "o")
    poses = "".join(
        f'<g class="joseante-pose{index}">{painted(sprite(name))}</g>' for index, name in enumerate(names)
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -1000 {width * UNIT} 1300" width="{width * UNIT}" height="1300"'
        f' shape-rendering="crispEdges" role="img" aria-label="{NAME}"><title>{NAME}</title><style>{keyframes}{rules}</style>'
        f'<g transform="scale({UNIT})">{letters}'
        f'<g class="joseante-disc"><g transform="translate({disc_x + 6.5} {DISC_TOP + 6.5})"><g class="joseante-spin">'
        f'<g transform="translate(-6.5 -6.5)">{disc_svg(theme)}</g></g></g></g>'
        f'<g class="joseante-thief" transform="translate({-SPRITE_W} 0)"><g class="joseante-turn">'
        f'<g transform="translate({-SPRITE_AX} {FLOOR - SPRITE_H})">{poses}</g></g></g></g></svg>\n'
    )


def portrait() -> str:
    """Retrato de la ficha de «Acerca de»: el ladrón ante la pared de medir."""
    width, height = 32, 32
    lines = "".join(
        f'<path fill="{"#455A4A" if row % 10 == 0 else "#1A251D"}" d="M0 {row}h{width}v1h-{width}z"/>' for row in range(0, height, 5)
    )
    return (
        f'<svg viewBox="0 0 {width} {height}" shape-rendering="crispEdges" aria-hidden="true">{lines}'
        f'<path fill="#2A3A2E" d="M0 30h{width}v2h-{width}z"/>'
        f'<g transform="translate(5 {30 - SPRITE_H})">{painted(sprite("pie_impaciente.0"))}</g></svg>'
    )


def outputs() -> dict[Path, str]:
    data = {"svg": wordmark(THEMES["dark"]).strip(), "portrait": portrait(), "sceneMs": round(SCENE_S * 1000)}
    script = "// Generado por tools/generar_letrero.py: no se edita a mano.\n"
    script += f"window.JoseanteLetrero = {json.dumps(data, ensure_ascii=False)};\n"
    return {
        APP_OUT: script,
        README_OUT / "wordmark.svg": wordmark(THEMES["light"]),
        README_OUT / "wordmark-dark.svg": wordmark(THEMES["dark"]),
    }


def main() -> None:
    for target, text in outputs().items():
        target.write_text(text, encoding="utf-8", newline="\n")
        print(f"{target.name}: {len(text) / 1024:.0f} KB")


if __name__ == "__main__":
    main()
