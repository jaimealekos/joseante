"""Pruebas de `spotify`: metadatos públicos del embed, sin red."""

import json
from pathlib import Path

import pytest

from joseante import web
from joseante.release import KIND_PLAYLIST, SERVICE_SPOTIFY
from joseante.spotify import (
    EMBED_URL,
    PLAYLIST_API_URL,
    PLAYLIST_PAGE,
    SpotifyError,
    fetch_release,
    parse_embed_entity,
    parse_spotify_url,
    release_from_entities,
)

FIXTURES = Path(__file__).parent / "fixtures"
_ALBUM_ID = "4aawyAB9vmqN3uQ7FjRGTy"
_TRACK_ID = "6OmhkSOpvYBokMKQxpIGx2"
_ALBUM_URL = f"https://open.spotify.com/album/{_ALBUM_ID}"
_COVER_SUFFIX = "ab67616d0000b2732c5b24ecfa39523a75c993c4"
_PREVIEW_URL = "https://p.scdn.co/mp3-preview/81b57845f672fa5a0af749489e311ffb9fd552fe"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _album_html() -> str:
    return _fixture("spotify_embed_album.html")


def _track_html() -> str:
    return _fixture("spotify_embed_track.html")


def _fake_fetch(*, album=None, track=None):
    """Doble de `fetch_text`: reparte fixtures o excepciones por tipo de URL."""

    def fetch(url: str) -> str:
        outcome = track if "/track/" in url else album
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return fetch


# --- parse_spotify_url ----------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"https://open.spotify.com/intl-es/album/{_ALBUM_ID}?si=abc", ("album", _ALBUM_ID)),
        (f"spotify:track:{_TRACK_ID}", ("track", _TRACK_ID)),
        (f"https://open.spotify.com/embed/album/{_ALBUM_ID}", ("album", _ALBUM_ID)),
        (f"https://open.spotify.com/track/{_TRACK_ID}", ("track", _TRACK_ID)),
        (f"https://play.spotify.com/album/{_ALBUM_ID}", ("album", _ALBUM_ID)),
        (f"spotify:album:{_ALBUM_ID}", ("album", _ALBUM_ID)),
    ],
)
def test_parse_spotify_url(url, expected):
    assert parse_spotify_url(url) == expected


def test_parse_spotify_url_unrecognized():
    with pytest.raises(SpotifyError):
        parse_spotify_url("https://example.com")


def test_parse_spotify_url_wrong_id_length():
    with pytest.raises(SpotifyError):
        parse_spotify_url("https://open.spotify.com/album/corto")


def test_parse_spotify_url_rejects_artist():
    with pytest.raises(SpotifyError) as excinfo:
        parse_spotify_url(f"spotify:artist:{_ALBUM_ID}")
    assert "artist" in str(excinfo.value)


# --- parse_embed_entity ---------------------------------------------------


def test_parse_embed_entity_album():
    entity = parse_embed_entity(_album_html())
    assert entity["type"] == "album"
    assert entity["name"] == "Global Warming"


def test_parse_embed_entity_without_script():
    with pytest.raises(SpotifyError):
        parse_embed_entity("<html></html>")


def test_parse_embed_entity_invalid_json():
    html = '<script id="__NEXT_DATA__" type="application/json">{no}</script>'
    with pytest.raises(SpotifyError):
        parse_embed_entity(html)


def test_parse_embed_entity_missing_keys():
    html = '<script id="__NEXT_DATA__" type="application/json">{"props":{}}</script>'
    with pytest.raises(SpotifyError):
        parse_embed_entity(html)


# --- release_from_entities ------------------------------------------------


def test_release_from_entities_album_without_tracks():
    entity = {
        "type": "album",
        "name": "Vacío",
        "subtitle": "Nadie",
        "visualIdentity": {"image": []},
        "trackList": [],
    }
    with pytest.raises(SpotifyError, match="no tiene pistas"):
        release_from_entities(_ALBUM_URL, entity, None)


def test_release_from_entities_unknown_type():
    entity = {"type": "playlist", "name": "Lista"}
    with pytest.raises(SpotifyError) as excinfo:
        release_from_entities(_ALBUM_URL, entity, None)
    assert "playlist" in str(excinfo.value)


def test_release_from_entities_cover_uses_largest_width():
    entity = parse_embed_entity(_album_html())
    release = release_from_entities(_ALBUM_URL, entity, None)
    assert release.cover_url.endswith(_COVER_SUFFIX)


def test_release_from_entities_cover_without_max_width():
    entity = {
        "type": "track",
        "name": "X",
        "artists": [{"name": "A"}],
        "duration": 1000,
        "visualIdentity": {"image": [{"url": "https://cover/only"}]},
    }
    release = release_from_entities(_ALBUM_URL, entity, None)
    assert release.cover_url == "https://cover/only"


def test_release_from_entities_year_needs_ascii_digits():
    entity = {
        "type": "track",
        "name": "X",
        "artists": [{"name": "A"}],
        "releaseDate": {"isoString": "²012-01-01T00:00:00Z"},
        "duration": 1000,
        "visualIdentity": {"image": []},
    }
    release = release_from_entities(_ALBUM_URL, entity, None)
    assert release.year == ""


def test_release_from_entities_track_preview_url():
    entity = {
        "type": "track",
        "name": "X",
        "artists": [{"name": "A"}],
        "duration": 1000,
        "audioPreview": {"url": _PREVIEW_URL},
        "visualIdentity": {"image": []},
    }
    release = release_from_entities(_ALBUM_URL, entity, None)
    assert release.tracks[0].preview_url == _PREVIEW_URL


def test_release_from_entities_preview_without_audio_preview_is_empty():
    entity = {
        "type": "track",
        "name": "X",
        "artists": [{"name": "A"}],
        "duration": 1000,
        "visualIdentity": {"image": []},
    }
    release = release_from_entities(_ALBUM_URL, entity, None)
    assert release.tracks[0].preview_url == ""


def test_release_from_entities_preview_requires_https():
    entity = {
        "type": "track",
        "name": "X",
        "artists": [{"name": "A"}],
        "duration": 1000,
        "audioPreview": {"url": "http://x/preview"},
        "visualIdentity": {"image": []},
    }
    release = release_from_entities(_ALBUM_URL, entity, None)
    assert release.tracks[0].preview_url == ""


def test_release_from_entities_missing_duration_is_zero():
    entity = {
        "type": "track",
        "name": "X",
        "artists": [{"name": "A"}],
        "visualIdentity": {"image": []},
    }
    release = release_from_entities(_ALBUM_URL, entity, None)
    assert release.tracks[0].duration == 0.0


# --- fetch_release --------------------------------------------------------


def test_fetch_release_album():
    release = fetch_release(
        _ALBUM_URL, fetch_text=_fake_fetch(album=_album_html(), track=_track_html())
    )

    assert release.service == "spotify"
    assert release.kind == "album"
    assert release.title == "Global Warming"
    assert release.artist == "Pitbull"
    assert release.year == "2012"
    assert release.cover_url.endswith(_COVER_SUFFIX)
    assert [track.number for track in release.tracks] == list(range(1, 19))
    first = release.tracks[0]
    assert first.title == "Global Warming (feat. Sensato)"
    assert first.artist == "Pitbull, Sensato"
    assert first.duration == 85.4
    assert first.preview_url == _PREVIEW_URL


def test_fetch_release_album_year_empty_when_second_request_fails():
    release = fetch_release(
        _ALBUM_URL,
        fetch_text=_fake_fetch(album=_album_html(), track=web.WebError("sin red")),
    )

    assert release.year == ""
    assert len(release.tracks) == 18


def test_fetch_release_album_year_empty_when_second_parse_fails():
    release = fetch_release(
        _ALBUM_URL,
        fetch_text=_fake_fetch(album=_album_html(), track="<html></html>"),
    )

    assert release.year == ""
    assert len(release.tracks) == 18


def test_fetch_release_track():
    release = fetch_release(
        f"https://open.spotify.com/track/{_TRACK_ID}",
        fetch_text=_fake_fetch(track=_track_html()),
    )

    assert release.kind == "track"
    assert release.title == ""
    assert release.artist == "Pitbull, Sensato"
    assert release.year == "2012"
    assert len(release.tracks) == 1
    track = release.tracks[0]
    assert track.number == 1
    assert track.title == "Global Warming (feat. Sensato)"
    assert track.duration == 85.4
    assert track.preview_url == _PREVIEW_URL


def test_fetch_release_first_request_error_becomes_spotify_error():
    with pytest.raises(SpotifyError):
        fetch_release(_ALBUM_URL, fetch_text=_fake_fetch(album=web.WebError("sin red")))


def test_fetch_release_uses_embed_url():
    seen: list[str] = []

    def fetch(url: str) -> str:
        seen.append(url)
        return _album_html() if "/album/" in url else _track_html()

    fetch_release(_ALBUM_URL, fetch_text=fetch)

    assert seen[0] == EMBED_URL.format(kind="album", id=_ALBUM_ID)
    assert seen[1] == EMBED_URL.format(kind="track", id=_TRACK_ID)


# --- Ampliación: playlists ------------------------------------------------

_PLAYLIST_ID = "37i9dQZF1DXcBWIGoYBM5M"
_PLAYLIST_URL = f"https://open.spotify.com/playlist/{_PLAYLIST_ID}"
_TOKEN = "token-secreto-anonimo"


def _track_id(position: int) -> str:
    """Id de 22 caracteres de la pista de una posición."""
    return f"{position:022d}"


def _track_item(position: int, **overrides) -> dict:
    item = {
        "uri": f"spotify:track:{_track_id(position)}",
        "title": f"Tema {position}",
        "subtitle": f"Autor\xa0{position},\xa0Otro",
        "duration": 90000,
        "audioPreview": {"url": f"https://p.scdn.co/mp3-preview/{position}"},
    }
    item.update(overrides)
    return item


def _embed_html(entity: dict, *, token: str = _TOKEN) -> str:
    """Página embed mínima con el `__NEXT_DATA__` que lleva `entity`."""
    settings = {"session": {"accessToken": token}} if token else {}
    data = {
        "props": {
            "pageProps": {"state": {"data": {"entity": entity}, "settings": settings}}
        }
    }
    return (
        '<html><script id="__NEXT_DATA__" type="application/json">'
        f"{json.dumps(data)}</script></html>"
    )


def _playlist_entity(count: int, **overrides) -> dict:
    entity = {
        "type": "playlist",
        "name": "Mi\xa0lista",
        "visualIdentity": {"image": [{"url": "https://i.scdn.co/grande", "maxWidth": 640}]},
        "trackList": [_track_item(position) for position in range(1, count + 1)],
    }
    entity.update(overrides)
    return entity


def _single_track_html(track_id: str) -> str:
    position = int(track_id)
    return _embed_html(
        {
            "type": "track",
            "name": f"Tema {position}",
            "artists": [{"name": f"Autor {position}"}, {"name": "Otro"}],
            "duration": 90000,
        }
    )


def _playlist_fetch_text(entity: dict, *, failing: tuple[str, ...] = (), token=_TOKEN):
    """`fetch_text` falso: embed de la playlist y embed de cada pista."""

    def fetch(url: str) -> str:
        if "/playlist/" in url:
            return _embed_html(entity, token=token)
        track_id = url.rsplit("/", 1)[-1]
        if track_id in failing:
            raise web.WebError(f"fallo en {url}")
        return _single_track_html(track_id)

    return fetch


def _api_page(length: int, *positions) -> dict:
    """Respuesta de la API: `positions` son números de pista o uris sueltos."""
    items = [
        {"uri": item if isinstance(item, str) else f"spotify:track:{_track_id(item)}"}
        for item in positions
    ]
    return {"length": length, "contents": {"items": items, "truncated": False}}


def _fetch_json_serving(*pages):
    """`fetch_json` falso que sirve `pages` en orden y guarda sus llamadas."""
    calls = []
    pending = list(pages)

    def fetch_json(url, headers):
        calls.append((url, headers))
        return pending.pop(0)

    fetch_json.calls = calls
    return fetch_json


def _failing_fetch_json(url, headers):
    raise web.WebError(f"No se pudo descargar {url}: HTTP 401.")


@pytest.mark.parametrize(
    "url",
    [
        _PLAYLIST_URL,
        f"{_PLAYLIST_URL}?si=abc",
        f"spotify:playlist:{_PLAYLIST_ID}",
        f"https://open.spotify.com/user/alguien/playlist/{_PLAYLIST_ID}",
        f"https://open.spotify.com/intl-es/playlist/{_PLAYLIST_ID}",
        f"https://open.spotify.com/intl-es/user/alguien/playlist/{_PLAYLIST_ID}",
        f"https://open.spotify.com/embed/playlist/{_PLAYLIST_ID}",
    ],
)
def test_parse_spotify_url_accepts_playlist(url):
    assert parse_spotify_url(url) == ("playlist", _PLAYLIST_ID)


def test_error_messages_mention_playlists():
    with pytest.raises(SpotifyError) as wrong_kind:
        parse_spotify_url(f"spotify:artist:{_ALBUM_ID}")
    assert "canciones, álbumes y playlists" in str(wrong_kind.value)

    with pytest.raises(SpotifyError) as unrecognized:
        parse_spotify_url("https://example.com")
    assert "playlist" in str(unrecognized.value)


def test_playlist_of_three_tracks_needs_no_pagination():
    release = fetch_release(
        _PLAYLIST_URL,
        fetch_text=_playlist_fetch_text(_playlist_entity(3)),
        fetch_json=_fetch_json_serving(),
    )

    assert release.kind == KIND_PLAYLIST
    assert release.service == SERVICE_SPOTIFY
    assert release.url == _PLAYLIST_URL
    assert release.title == "Mi lista"
    assert release.artist == ""
    assert release.year == ""
    assert release.cover_url == "https://i.scdn.co/grande"
    assert release.declared_total == 0
    assert [track.number for track in release.tracks] == [1, 2, 3]
    assert release.tracks[0].artist == "Autor 1, Otro"
    assert release.tracks[1].title == "Tema 2"
    assert release.tracks[2].duration == 90.0
    assert release.tracks[2].preview_url == "https://p.scdn.co/mp3-preview/3"


def test_playlist_numbers_skip_empty_titles():
    entity = _playlist_entity(3)
    entity["trackList"][1]["title"] = " "

    release = release_from_entities(_PLAYLIST_URL, entity, None)

    assert [track.title for track in release.tracks] == ["Tema 1", "Tema 3"]
    assert [track.number for track in release.tracks] == [1, 2]


def test_playlist_without_tracks_raises():
    with pytest.raises(SpotifyError):
        release_from_entities(_PLAYLIST_URL, _playlist_entity(0), None)


def test_playlist_of_102_tracks_paginates_in_order():
    fetch_json = _fetch_json_serving(
        _api_page(102, 101, "spotify:episode:abc", 102)
    )

    release = fetch_release(
        _PLAYLIST_URL,
        fetch_text=_playlist_fetch_text(_playlist_entity(100)),
        fetch_json=fetch_json,
    )

    assert [track.number for track in release.tracks] == list(range(1, 103))
    assert release.tracks[100].title == "Tema 101"
    assert release.tracks[100].artist == "Autor 101, Otro"
    assert release.tracks[101].title == "Tema 102"
    assert release.declared_total == 0
    url, headers = fetch_json.calls[0]
    assert url == PLAYLIST_API_URL.format(
        id=_PLAYLIST_ID, offset=100, length=PLAYLIST_PAGE
    )
    assert headers == {
        "Authorization": f"Bearer {_TOKEN}",
        "Accept": "application/json",
    }


def test_playlist_requests_every_page_until_length():
    fetch_json = _fetch_json_serving(
        _api_page(250, *range(101, 201)), _api_page(250, *range(201, 251))
    )

    release = fetch_release(
        _PLAYLIST_URL,
        fetch_text=_playlist_fetch_text(_playlist_entity(100)),
        fetch_json=fetch_json,
    )

    assert len(fetch_json.calls) == 2
    assert "from=200&length=100" in fetch_json.calls[1][0]
    assert [track.title for track in release.tracks[-2:]] == ["Tema 249", "Tema 250"]
    assert release.tracks[-1].number == 250


def test_playlist_fetch_json_failure_keeps_embed_tracks_and_notifies():
    notices = []

    release = fetch_release(
        _PLAYLIST_URL,
        fetch_text=_playlist_fetch_text(_playlist_entity(100)),
        fetch_json=_failing_fetch_json,
        on_notice=notices.append,
    )

    assert len(release.tracks) == 100
    assert release.declared_total == 0
    assert notices
    assert all(_TOKEN not in notice for notice in notices)


def test_playlist_notice_hides_token_even_if_the_error_carries_it():
    def leaking_fetch_json(url, headers):
        raise web.WebError(f"fallo con {headers['Authorization']}")

    notices = []

    fetch_release(
        _PLAYLIST_URL,
        fetch_text=_playlist_fetch_text(_playlist_entity(100)),
        fetch_json=leaking_fetch_json,
        on_notice=notices.append,
    )

    assert notices
    assert all(_TOKEN not in notice for notice in notices)


def test_playlist_failure_without_on_notice_is_not_an_error():
    release = fetch_release(
        _PLAYLIST_URL,
        fetch_text=_playlist_fetch_text(_playlist_entity(100)),
        fetch_json=_failing_fetch_json,
    )
    assert len(release.tracks) == 100


def test_playlist_without_token_keeps_embed_tracks_and_notifies():
    notices = []
    fetch_json = _fetch_json_serving()

    release = fetch_release(
        _PLAYLIST_URL,
        fetch_text=_playlist_fetch_text(_playlist_entity(100), token=""),
        fetch_json=fetch_json,
        on_notice=notices.append,
    )

    assert len(release.tracks) == 100
    assert fetch_json.calls == []
    assert notices


@pytest.mark.parametrize("page", [{"length": "x"}, ["no", "dict"], {"length": 102}])
def test_playlist_malformed_answer_is_not_an_error(page):
    notices = []

    release = fetch_release(
        _PLAYLIST_URL,
        fetch_text=_playlist_fetch_text(_playlist_entity(100)),
        fetch_json=_fetch_json_serving(page),
        on_notice=notices.append,
    )

    assert len(release.tracks) == 100
    assert notices


def test_playlist_failure_on_second_page_keeps_known_total():
    fetched = []

    def fetch_json(url, headers):
        fetched.append(url)
        if len(fetched) > 1:
            raise web.WebError("fallo")
        return _api_page(300, *range(101, 201))

    notices = []
    release = fetch_release(
        _PLAYLIST_URL,
        fetch_text=_playlist_fetch_text(_playlist_entity(100)),
        fetch_json=fetch_json,
        on_notice=notices.append,
    )

    assert len(release.tracks) == 200
    assert release.declared_total == 300
    assert notices


def test_playlist_failed_track_is_skipped_and_total_kept():
    release = fetch_release(
        _PLAYLIST_URL,
        fetch_text=_playlist_fetch_text(
            _playlist_entity(100), failing=(_track_id(101),)
        ),
        fetch_json=_fetch_json_serving(_api_page(102, 101, 102)),
    )

    assert release.declared_total == 102
    assert len(release.tracks) == 101
    assert release.tracks[100].title == "Tema 102"
    assert release.tracks[100].number == 101


def test_playlist_of_exactly_100_tracks_declares_zero():
    release = fetch_release(
        _PLAYLIST_URL,
        fetch_text=_playlist_fetch_text(_playlist_entity(100)),
        fetch_json=_fetch_json_serving(_api_page(100)),
    )

    assert len(release.tracks) == 100
    assert release.declared_total == 0


def test_fetch_json_default_uses_web_fetch_text_with_headers(monkeypatch):
    calls = []

    def fake_fetch_text(url, *, headers=None):
        calls.append(headers)
        if "/playlist/v2/" in url:
            return json.dumps(_api_page(100))
        return _embed_html(_playlist_entity(100))

    monkeypatch.setattr(web, "fetch_text", fake_fetch_text)

    release = fetch_release(_PLAYLIST_URL)

    assert len(release.tracks) == 100
    assert calls[-1]["Authorization"] == f"Bearer {_TOKEN}"


def test_playlist_cover_falls_back_to_cover_art():
    entity = _playlist_entity(1)
    del entity["visualIdentity"]
    entity["coverArt"] = {"sources": [{"url": "https://i.scdn.co/cover"}]}

    release = release_from_entities(_PLAYLIST_URL, entity, None)

    assert release.cover_url == "https://i.scdn.co/cover"


@pytest.mark.parametrize("cover_art", [None, {}, {"sources": []}, {"sources": ["x"]}])
def test_playlist_without_any_cover_is_empty(cover_art):
    entity = _playlist_entity(1, visualIdentity=None, coverArt=cover_art)
    assert release_from_entities(_PLAYLIST_URL, entity, None).cover_url == ""
