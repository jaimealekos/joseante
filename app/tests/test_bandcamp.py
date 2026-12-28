"""Pruebas del módulo bandcamp: parse_page, fetch_release y search_tracks, sin red."""

import json
from html import escape
from pathlib import Path

import pytest

from joseante import web
from joseante.bandcamp import (
    COVER_URL,
    SEARCH_API,
    SEARCH_LIMIT,
    STREAM_FORMAT,
    BandcampError,
    fetch_release,
    parse_page,
    search_tracks,
)
from joseante.trackmatch import SOURCE_BANDCAMP

_FIXTURES = Path(__file__).parent / "fixtures"
_ALBUM_URL = "https://bonobomusic.bandcamp.com/album/black-sands-remixed"
_TRACK_URL = "https://bonobomusic.bandcamp.com/track/prelude-lapalux-remix"
_STREAM_TITLE = "Eyesdown (Machinedrum Remix)"


def _fixture(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


def _page(tralbum: dict, *, embed: dict | None = None) -> str:
    """Página mínima con el `data-tralbum` (y `data-embed`) indicados."""
    page = f'<html><div data-tralbum="{escape(json.dumps(tralbum))}"></div>'
    if embed is not None:
        page += f'<div data-embed="{escape(json.dumps(embed))}"></div>'
    return page + "</html>"


# --- parse_page: fixture de álbum (criterios 1 y 2) -----------------------


def test_album_fixture_metadata():
    release = parse_page(_fixture("bandcamp_album.html"), _ALBUM_URL)

    assert release.service == "bandcamp"
    assert release.kind == "album"
    assert release.artist == "Bonobo"
    assert release.title == "Black Sands Remixed"
    assert release.year == "2012"
    assert release.url == _ALBUM_URL
    assert release.cover_url == "https://f4.bcbits.com/img/a3807881250_10.jpg"


def test_album_fixture_tracks_numbered_in_order():
    release = parse_page(_fixture("bandcamp_album.html"), _ALBUM_URL)

    assert len(release.tracks) == 15
    assert [track.number for track in release.tracks] == list(range(1, 16))


def test_album_fixture_only_stream_track_has_stream():
    release = parse_page(_fixture("bandcamp_album.html"), _ALBUM_URL)

    with_stream = [track for track in release.tracks if track.stream_url]
    assert len(with_stream) == 1

    streamed = with_stream[0]
    assert streamed.title == _STREAM_TITLE
    assert streamed.stream_url.startswith("https://")
    assert streamed.duration == pytest.approx(215.827)

    for track in release.tracks:
        if track is not streamed:
            assert track.stream_url == ""
    assert all(track.artist == "" for track in release.tracks)


def test_album_fixture_preview_url_follows_stream_url():
    release = parse_page(_fixture("bandcamp_album.html"), _ALBUM_URL)

    for track in release.tracks:
        assert track.preview_url == track.stream_url


# --- parse_page: fixture de canción (criterio 3) --------------------------


def test_track_fixture_metadata_and_single_track():
    release = parse_page(_fixture("bandcamp_track.html"), _TRACK_URL)

    assert release.kind == "track"
    assert release.artist == "Bonobo"
    assert release.title == "Black Sands Remixed"
    assert release.year == "2012"
    assert len(release.tracks) == 1
    assert release.tracks[0].number == 1
    assert release.tracks[0].stream_url == ""
    assert release.tracks[0].preview_url == ""


def test_track_kind_forces_number_one_even_with_track_num():
    tralbum = {
        "item_type": "track",
        "artist": "X",
        "current": {"title": "Una Canción"},
        "trackinfo": [{"title": "Una Canción", "track_num": 5}],
    }
    release = parse_page(_page(tralbum), _TRACK_URL)
    assert release.kind == "track"
    assert release.tracks[0].number == 1


# --- parse_page: errores (criterios 4 y 5) --------------------------------


def test_parse_page_without_tralbum_raises():
    with pytest.raises(BandcampError):
        parse_page("<html></html>", _ALBUM_URL)


def test_parse_page_invalid_json_raises():
    page = '<html><div data-tralbum="no es json"></div></html>'
    with pytest.raises(BandcampError):
        parse_page(page, _ALBUM_URL)


def test_parse_page_unsupported_item_type_raises():
    page = _page({"item_type": "band", "artist": "Bonobo", "trackinfo": []})
    with pytest.raises(BandcampError) as excinfo:
        parse_page(page, _ALBUM_URL)
    assert "álbumes" in str(excinfo.value)


def test_parse_page_empty_trackinfo_raises():
    page = _page({"item_type": "album", "artist": "X", "trackinfo": []})
    with pytest.raises(BandcampError):
        parse_page(page, _ALBUM_URL)


# --- parse_page: casos límite ---------------------------------------------


def test_parse_page_year_falls_back_to_current_release_date():
    tralbum = {
        "item_type": "album",
        "artist": "X",
        "current": {"title": "LP", "release_date": "13 Feb 2012 00:00:00 GMT"},
        "trackinfo": [{"title": "t", "track_num": 1}],
    }
    assert parse_page(_page(tralbum), _ALBUM_URL).year == "2012"


def test_parse_page_without_dates_has_empty_year():
    tralbum = {
        "item_type": "album",
        "artist": "X",
        "current": {"title": "LP"},
        "trackinfo": [{"title": "t", "track_num": 1}],
    }
    assert parse_page(_page(tralbum), _ALBUM_URL).year == ""


def test_parse_page_cover_falls_back_to_og_image():
    page = (
        '<html><head><meta property="og:image" content="https://x/portada.jpg">'
        "</head>"
        + _page(
            {
                "item_type": "album",
                "artist": "X",
                "current": {"title": "LP"},
                "trackinfo": [{"title": "t", "track_num": 1}],
            }
        )
        + "</html>"
    )
    assert parse_page(page, _ALBUM_URL).cover_url == "https://x/portada.jpg"


def test_parse_page_og_image_unescapes_entities():
    page = (
        '<html><head>'
        '<meta property="og:image" content="https://x/a&amp;b.jpg">'
        "</head>"
        + _page(
            {
                "item_type": "album",
                "artist": "X",
                "current": {"title": "LP"},
                "trackinfo": [{"title": "t", "track_num": 1}],
            }
        )
        + "</html>"
    )
    assert parse_page(page, _ALBUM_URL).cover_url == "https://x/a&b.jpg"


def test_parse_page_without_art_id_or_og_image_has_empty_cover():
    tralbum = {
        "item_type": "album",
        "artist": "X",
        "current": {"title": "LP"},
        "trackinfo": [{"title": "t", "track_num": 1}],
    }
    assert parse_page(_page(tralbum), _ALBUM_URL).cover_url == ""


def test_parse_page_track_number_falls_back_to_position():
    tralbum = {
        "item_type": "album",
        "artist": "X",
        "current": {"title": "LP"},
        "trackinfo": [{"title": "a"}, {"title": "b", "track_num": 0}],
    }
    release = parse_page(_page(tralbum), _ALBUM_URL)
    assert [track.number for track in release.tracks] == [1, 2]


def test_parse_page_duration_defaults_to_zero():
    tralbum = {
        "item_type": "album",
        "artist": "X",
        "current": {"title": "LP"},
        "trackinfo": [{"title": "a", "track_num": 1, "duration": None}],
    }
    assert parse_page(_page(tralbum), _ALBUM_URL).tracks[0].duration == 0.0


def test_parse_page_duration_empty_string_is_zero():
    tralbum = {
        "item_type": "album",
        "artist": "X",
        "current": {"title": "LP"},
        "trackinfo": [{"title": "a", "track_num": 1, "duration": ""}],
    }
    assert parse_page(_page(tralbum), _ALBUM_URL).tracks[0].duration == 0.0


def test_parse_page_duration_not_numeric_raises():
    tralbum = {
        "item_type": "album",
        "artist": "X",
        "current": {"title": "LP"},
        "trackinfo": [{"title": "a", "track_num": 1, "duration": "mucho"}],
    }
    with pytest.raises(BandcampError) as excinfo:
        parse_page(_page(tralbum), _ALBUM_URL)
    assert "Duración" in str(excinfo.value)


def test_parse_page_stream_uses_mp3_128_only():
    tralbum = {
        "item_type": "album",
        "artist": "X",
        "current": {"title": "LP"},
        "trackinfo": [
            {"title": "a", "track_num": 1, "file": {"mp3-128": "https://a/128"}},
            {"title": "b", "track_num": 2, "file": {"mp3-v0": "https://b/v0"}},
            {"title": "c", "track_num": 3, "file": None},
        ],
    }
    release = parse_page(_page(tralbum), _ALBUM_URL)
    assert [track.stream_url for track in release.tracks] == ["https://a/128", "", ""]
    assert [track.preview_url for track in release.tracks] == ["https://a/128", "", ""]


def test_constants_have_expected_values():
    assert STREAM_FORMAT == "mp3-128"
    assert COVER_URL.format(art_id=7) == "https://f4.bcbits.com/img/a7_10.jpg"


def test_parse_page_track_kind_without_embed_title_is_empty():
    tralbum = {
        "item_type": "track",
        "artist": "X",
        "current": {"title": "Una Canción"},
        "trackinfo": [{"title": "Una Canción", "track_num": 1}],
    }
    assert parse_page(_page(tralbum), _TRACK_URL).title == ""


# --- fetch_release (criterios 6 y 7) --------------------------------------


def test_fetch_release_rejects_non_release_url_without_network():
    def boom(url: str) -> str:
        raise AssertionError("no debe pedir la página")

    with pytest.raises(BandcampError):
        fetch_release("https://bonobomusic.bandcamp.com/music", fetch_text=boom)


def test_fetch_release_returns_parsed_release():
    page = _fixture("bandcamp_album.html")
    calls: list[str] = []

    def fetch(url: str) -> str:
        calls.append(url)
        return page

    release = fetch_release(_ALBUM_URL, fetch_text=fetch)

    assert calls == [_ALBUM_URL]
    assert release.kind == "album"
    assert release.artist == "Bonobo"
    assert release.title == "Black Sands Remixed"
    assert release.year == "2012"
    assert len(release.tracks) == 15
    assert release.cover_url == "https://f4.bcbits.com/img/a3807881250_10.jpg"


def test_fetch_release_wraps_web_error():
    def fetch(url: str) -> str:
        raise web.WebError("No se pudo descargar " + url)

    with pytest.raises(BandcampError) as excinfo:
        fetch_release(_ALBUM_URL, fetch_text=fetch)

    assert "No se pudo descargar" in str(excinfo.value)


def test_fetch_release_accepts_track_path_with_default_fetcher(monkeypatch):
    page = _fixture("bandcamp_track.html")
    monkeypatch.setattr(web, "fetch_text_curl", lambda url: page)

    release = fetch_release(_TRACK_URL)

    assert release.kind == "track"
    assert release.url == _TRACK_URL


def test_fetch_release_default_uses_curl_fetcher(monkeypatch):
    page = _fixture("bandcamp_album.html")

    def boom(url: str) -> str:
        raise AssertionError("no debe usar urllib")

    monkeypatch.setattr(web, "fetch_text", boom)
    monkeypatch.setattr(web, "fetch_text_curl", lambda url: page)

    release = fetch_release(_ALBUM_URL)

    assert release.title == "Black Sands Remixed"


def test_fetch_release_antibot_page_raises(monkeypatch):
    monkeypatch.setattr(
        web, "fetch_text_curl", lambda url: "<html><title>Client Challenge</title></html>"
    )

    with pytest.raises(BandcampError) as excinfo:
        fetch_release(_ALBUM_URL)

    assert str(excinfo.value) == (
        "Bandcamp ha pedido una verificación antibot; abre el enlace en el navegador "
        "y vuelve a intentarlo."
    )


def test_fetch_release_parses_page_mentioning_client_challenge(monkeypatch):
    page = _fixture("bandcamp_album.html") + "<p>Client Challenge</p>"
    monkeypatch.setattr(web, "fetch_text_curl", lambda url: page)

    release = fetch_release(_ALBUM_URL)

    assert release.kind == "album"
    assert release.title == "Black Sands Remixed"


def test_fetch_release_rejects_foreign_host_with_album_path(monkeypatch):
    def boom(url: str) -> str:
        raise AssertionError("no debe pedir la página")

    monkeypatch.setattr(web, "fetch_text_curl", boom)

    with pytest.raises(BandcampError):
        fetch_release("https://example.com/album/x")


# --- search_tracks --------------------------------------------------------


def _search_body(results: list[dict]) -> str:
    """Respuesta del autocompletado con los resultados indicados."""
    return json.dumps({"auto": {"results": results}})


def _track_result(url: str, band_name: str = "Bonobo") -> dict:
    return {"type": "t", "band_name": band_name, "item_url_path": url}


def _streamable_track_page(title: str = "Prelude", *, artist: str = "Bonobo") -> str:
    """Página de una pista con `mp3-128` de escucha abierta."""
    tralbum = {
        "item_type": "track",
        "artist": artist,
        "current": {"title": title},
        "trackinfo": [
            {
                "title": title,
                "track_num": 1,
                "duration": 120.0,
                "file": {"mp3-128": "https://cdn.bcbits.com/stream/track.mp3"},
            }
        ],
    }
    return _page(tralbum, embed={"album_embed_data": {"album_title": "Black Sands Remixed"}})


def test_search_tracks_queries_only_track_results():
    body = _search_body(
        [
            {"type": "a", "item_url_path": "https://x.bandcamp.com/album/y"},
            _track_result("https://x.bandcamp.com/track/a"),
            _track_result("https://x.bandcamp.com/track/b"),
        ]
    )
    consulted: list[str] = []

    def fetch(url: str) -> str:
        consulted.append(url)
        return _streamable_track_page()

    candidates = search_tracks("q", post_json=lambda u, p: body, fetch_text=fetch)

    assert consulted == [
        "https://x.bandcamp.com/track/a",
        "https://x.bandcamp.com/track/b",
    ]
    assert len(candidates) == 2
    first = candidates[0]
    assert first.source == SOURCE_BANDCAMP
    assert first.url == "https://x.bandcamp.com/track/a"
    assert first.title == "Prelude"
    assert first.artist == "Bonobo"
    assert first.duration == pytest.approx(120.0)
    assert first.stream_url == "https://cdn.bcbits.com/stream/track.mp3"


def test_search_tracks_sends_expected_payload():
    sent: list[tuple[str, dict]] = []

    def post(url: str, payload: dict) -> str:
        sent.append((url, payload))
        return _search_body([])

    search_tracks("bonobo eyesdown", post_json=post, fetch_text=lambda u: "")

    assert sent == [
        (
            SEARCH_API,
            {
                "search_text": "bonobo eyesdown",
                "search_filter": "t",
                "full_page": False,
                "fan_id": None,
            },
        )
    ]


def test_search_tracks_ignores_http_and_missing_paths():
    body = _search_body(
        [
            {"type": "t", "item_url_path": "http://x.bandcamp.com/track/a"},
            {"type": "t", "item_url_path": None},
            {"type": "t"},
        ]
    )
    consulted: list[str] = []

    def fetch(url: str) -> str:
        consulted.append(url)
        return _streamable_track_page()

    assert search_tracks("q", post_json=lambda u, p: body, fetch_text=fetch) == []
    assert consulted == []


def test_search_tracks_skips_page_that_fails():
    body = _search_body(
        [
            _track_result("https://x.bandcamp.com/track/bad"),
            _track_result("https://x.bandcamp.com/track/ok"),
        ]
    )

    def fetch(url: str) -> str:
        if url.endswith("/bad"):
            raise BandcampError("no se pudo leer")
        return _streamable_track_page()

    candidates = search_tracks("q", post_json=lambda u, p: body, fetch_text=fetch)

    assert [candidate.url for candidate in candidates] == [
        "https://x.bandcamp.com/track/ok"
    ]


def test_search_tracks_skips_album_page():
    album_page = _page(
        {
            "item_type": "album",
            "artist": "X",
            "current": {"title": "LP"},
            "trackinfo": [{"title": "t", "track_num": 1}],
        }
    )
    body = _search_body([_track_result("https://x.bandcamp.com/track/a")])

    candidates = search_tracks("q", post_json=lambda u, p: body, fetch_text=lambda u: album_page)

    assert candidates == []


def test_search_tracks_ignores_non_dict_results():
    body = json.dumps({"auto": {"results": [None, "x", 7]}})

    candidates = search_tracks("q", post_json=lambda u, p: body, fetch_text=lambda u: "")

    assert candidates == []


def test_search_tracks_skips_page_without_stream():
    body = _search_body([_track_result("https://x.bandcamp.com/track/sin-stream")])

    candidates = search_tracks(
        "q",
        post_json=lambda u, p: body,
        fetch_text=lambda url: _fixture("bandcamp_track.html"),
    )

    assert candidates == []


def test_search_tracks_falls_back_to_band_name():
    page = _streamable_track_page(artist="")
    body = _search_body(
        [_track_result("https://x.bandcamp.com/track/a", band_name="Otro Nombre")]
    )

    candidates = search_tracks("q", post_json=lambda u, p: body, fetch_text=lambda u: page)

    assert candidates[0].artist == "Otro Nombre"


def test_search_tracks_respects_search_limit():
    body = _search_body(
        [_track_result(f"https://x.bandcamp.com/track/{i}") for i in range(5)]
    )
    consulted: list[str] = []

    def fetch(url: str) -> str:
        consulted.append(url)
        return _streamable_track_page()

    candidates = search_tracks("q", post_json=lambda u, p: body, fetch_text=fetch)

    assert len(consulted) == SEARCH_LIMIT == 3
    assert len(candidates) == SEARCH_LIMIT


def test_search_tracks_broken_json_raises():
    with pytest.raises(BandcampError) as excinfo:
        search_tracks("q", post_json=lambda u, p: "no es json", fetch_text=lambda u: "")
    assert str(excinfo.value) == "La búsqueda de Bandcamp devolvió un formato inesperado."


def test_search_tracks_without_results_list_raises():
    with pytest.raises(BandcampError) as excinfo:
        search_tracks(
            "q", post_json=lambda u, p: json.dumps({"auto": {}}), fetch_text=lambda u: ""
        )
    assert str(excinfo.value) == "La búsqueda de Bandcamp devolvió un formato inesperado."


def test_search_tracks_wraps_web_error():
    def post(url: str, payload: dict) -> str:
        raise web.WebError("No se pudo descargar " + url)

    with pytest.raises(BandcampError) as excinfo:
        search_tracks("q", post_json=post, fetch_text=lambda u: "")

    assert "No se pudo descargar" in str(excinfo.value)
