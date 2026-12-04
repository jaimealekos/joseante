"""Pruebas del historial: claves de URL, lectura/escritura y búsqueda."""

import json
from pathlib import Path

import pytest

from joseante import history
from joseante.history import Entry, add, find, load, url_key


def _entry(date="2026-12-04T11:47", url="https://x.com/a", key="x.com/a", **rest):
    return Entry(
        date=date,
        url=url,
        key=key,
        title=rest.get("title", "Título"),
        kind=rest.get("kind", "video"),
        paths=tuple(rest.get("paths", ("a.mp4",))),
        folder=rest.get("folder", "F"),
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=abc&list=PL1&t=30",
        "https://youtu.be/abc?si=rastro",
        "https://m.youtube.com/watch?v=abc",
        "https://youtube.com/shorts/abc",
        "https://music.youtube.com/watch?v=abc&feature=share",
    ],
)
def test_youtube_urls_share_a_key(url):
    assert url_key(url) == "youtube:abc"


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/playlist?list=PL1",
        "https://music.youtube.com/playlist?list=PL1&si=rastro",
    ],
)
def test_youtube_playlists_have_their_own_key(url):
    assert url_key(url) == "youtube-list:PL1"


def test_other_pages_drop_scheme_tracking_and_order_the_query():
    url = (
        "https://WWW.Example.COM:443/Ruta/?b=2&utm_source=x&a=1"
        "&si=rastro&feature=share#fragmento"
    )

    assert url_key(url) == "example.com:443/Ruta?a=1&b=2"


def test_trailing_slash_is_dropped():
    assert url_key("https://example.com/ruta/") == "example.com/ruta"


def test_load_missing_file_returns_empty(tmp_path):
    assert load(tmp_path / "no-existe.jsonl") == ([], 0)


def test_load_counts_bad_lines_and_returns_newest_first(tmp_path):
    path = tmp_path / "historial.jsonl"
    first = _entry(date="2026-12-04T10:00", url="https://x.com/uno", key="x.com/uno")
    second = _entry(date="2026-12-04T11:00", url="https://x.com/dos", key="x.com/dos")
    add(path, first)
    add(path, second)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("no es json\n")

    entries, bad = load(path)

    assert bad == 1
    assert [entry.url for entry in entries] == [
        "https://x.com/dos",
        "https://x.com/uno",
    ]


def test_load_propagates_read_errors(tmp_path):
    with pytest.raises(OSError):
        load(tmp_path)


def test_add_keeps_only_the_last_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "MAX_ENTRIES", 3)
    path = tmp_path / "historial.jsonl"
    for index in range(5):
        add(
            path,
            _entry(
                date=f"2026-12-04T10:0{index}",
                url=f"https://x.com/{index}",
                key=f"x.com/{index}",
            ),
        )

    entries, bad = load(path)

    assert bad == 0
    assert [entry.url for entry in entries] == [
        "https://x.com/4",
        "https://x.com/3",
        "https://x.com/2",
    ]


def test_add_writes_one_json_object_per_line(tmp_path):
    path = tmp_path / "historial.jsonl"
    add(path, _entry())

    lines = path.read_text(encoding="utf-8").splitlines()

    assert len(lines) == 1
    assert json.loads(lines[0])["title"] == "Título"


def test_find_returns_the_newest_with_the_same_key():
    old = _entry(date="2026-12-01T10:00", url="https://x.com/a", key="x.com/a")
    new = _entry(date="2026-12-04T10:00", url="https://x.com/a?otra=1", key="x.com/a")
    other = _entry(date="2026-12-03T10:00", url="https://x.com/b", key="x.com/b")

    assert find([old, other, new], "https://x.com/a") is new


def test_find_without_a_match_returns_none():
    assert find([_entry()], "https://x.com/otra") is None


def test_tests_never_write_in_the_real_data_dir(tmp_path):
    from joseante import controller

    assert controller.data_dir() == tmp_path


def test_load_skips_bytes_that_are_not_utf8(tmp_path):
    path = tmp_path / "historial.jsonl"
    good = _entry()
    path.write_bytes(
        b"\xff\xfe\n"
        + json.dumps(
            {
                "date": good.date,
                "url": good.url,
                "key": good.key,
                "title": good.title,
                "kind": good.kind,
                "paths": list(good.paths),
                "folder": good.folder,
            }
        ).encode("utf-8")
        + b"\n"
    )

    entries, bad = load(path)

    assert bad == 1
    assert [entry.url for entry in entries] == [good.url]


def test_url_key_keeps_the_port_and_drops_the_user():
    assert (
        url_key("https://usuario:clave@Example.com:8443/ruta/?b=2")
        == "example.com:8443/ruta?b=2"
    )

