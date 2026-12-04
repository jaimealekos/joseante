"""Pruebas de `ytmusic`: búsquedas y pistas, con cliente doble y sin red."""

import locale

import pytest
import requests

from joseante import ytmusic
from joseante.trackmatch import SOURCE_YTMUSIC, AlbumHit, Candidate

_SONG = {
    "videoId": "Smi8vAbm_8o",
    "title": "Digital Love",
    "artists": [{"name": "Daft Punk", "id": "UC..."}],
    "duration_seconds": 302,
    "album": {"name": "Discovery"},
}
_ALBUM = {
    "browseId": "MPREb_7ltM34kr0mH",
    "title": "Discovery",
    "artists": [{"name": "Daft Punk"}],
    "year": "2001",
}
_GET_ALBUM = {
    "title": "Discovery",
    "artists": [{"name": "Daft Punk"}],
    "tracks": [
        {
            "videoId": "FGBhQbmPwH8",
            "title": "One More Time",
            "artists": [{"name": "Daft Punk"}],
            "duration_seconds": 321,
            "trackNumber": 1,
        }
    ],
}


class _FakeClient:
    """Doble de `ytmusicapi.YTMusic` con respuestas fijas."""

    def __init__(
        self,
        *,
        songs=None,
        albums=None,
        album=None,
        playlist=None,
        search_error=None,
        album_error=None,
        playlist_error=None,
        browse_id=None,
        browse_error=None,
    ):
        self._songs = songs
        self._albums = albums
        self._album = album
        self._playlist = playlist
        self._search_error = search_error
        self._album_error = album_error
        self._playlist_error = playlist_error
        self._browse_id = browse_id
        self._browse_error = browse_error
        self.calls: list[dict] = []
        self.album_calls: list[str] = []
        self.playlist_calls: list[dict] = []
        self.browse_calls: list[str] = []

    def search(self, query, filter=None, limit=None):
        self.calls.append({"query": query, "filter": filter, "limit": limit})
        if self._search_error is not None:
            raise self._search_error
        return self._songs if filter == "songs" else self._albums

    def get_album(self, browse_id):
        self.album_calls.append(browse_id)
        if self._album_error is not None:
            raise self._album_error
        return self._album

    def get_playlist(self, playlist_id, limit=None):
        self.playlist_calls.append({"playlist_id": playlist_id, "limit": limit})
        if self._playlist_error is not None:
            raise self._playlist_error
        return self._playlist

    def get_album_browse_id(self, playlist_id):
        self.browse_calls.append(playlist_id)
        if self._browse_error is not None:
            raise self._browse_error
        return self._browse_id


# --- search_songs ---------------------------------------------------------


def test_search_songs_joins_two_artists():
    song = dict(_SONG, artists=[{"name": "A"}, {"name": "B"}])
    result = ytmusic.search_songs("daft punk", client=_FakeClient(songs=[song]))

    assert result == [
        Candidate(
            source=SOURCE_YTMUSIC,
            url="https://music.youtube.com/watch?v=Smi8vAbm_8o",
            title="Digital Love",
            artist="A, B",
            duration=302.0,
        )
    ]


def test_search_songs_skips_without_video_id_and_defaults_duration():
    songs = [
        {"videoId": None, "title": "sin id", "artists": [{"name": "A"}]},
        {"videoId": "", "title": "vacío", "artists": [{"name": "A"}]},
        {"title": "sin clave", "artists": [{"name": "A"}]},
        {"videoId": "abc123", "title": "Válida", "artists": [{"name": "A"}]},
    ]
    result = ytmusic.search_songs("q", client=_FakeClient(songs=songs))

    assert len(result) == 1
    assert result[0].url == "https://music.youtube.com/watch?v=abc123"
    assert result[0].duration == 0.0


def test_search_songs_defaults_missing_title_to_empty():
    song = {"videoId": "abc123", "artists": [{"name": "A"}]}
    result = ytmusic.search_songs("q", client=_FakeClient(songs=[song]))

    assert result[0].title == ""


def test_search_songs_limits_to_five():
    songs = [dict(_SONG, videoId=f"v{index}") for index in range(7)]
    result = ytmusic.search_songs("q", client=_FakeClient(songs=songs))

    assert [candidate.url for candidate in result] == [
        f"https://music.youtube.com/watch?v=v{index}" for index in range(5)
    ]


def test_search_songs_skips_music_videos():
    songs = [
        {
            "videoId": "clip",
            "videoType": "MUSIC_VIDEO_TYPE_OMV",
            "artists": [{"name": "A"}],
        },
        {
            "videoId": "audio",
            "videoType": "MUSIC_VIDEO_TYPE_ATV",
            "artists": [{"name": "A"}],
        },
        {"videoId": "plain", "artists": [{"name": "A"}]},
    ]
    result = ytmusic.search_songs("q", client=_FakeClient(songs=songs))

    assert [candidate.url for candidate in result] == [
        "https://music.youtube.com/watch?v=audio",
        "https://music.youtube.com/watch?v=plain",
    ]


def test_search_songs_passes_filter_and_limit():
    client = _FakeClient(songs=[])
    ytmusic.search_songs("consulta", client=client)

    assert client.calls == [{"query": "consulta", "filter": "songs", "limit": 5}]


# --- search_albums --------------------------------------------------------


def test_search_albums_keeps_four_digit_year():
    result = ytmusic.search_albums("discovery", client=_FakeClient(albums=[_ALBUM]))

    assert result == [
        AlbumHit(
            browse_id="MPREb_7ltM34kr0mH",
            title="Discovery",
            artist="Daft Punk",
            year="2001",
        )
    ]


def test_search_albums_discards_bad_years():
    albums = [
        dict(_ALBUM, browseId="b1", year="abc"),
        {key: value for key, value in _ALBUM.items() if key != "year"},
    ]
    result = ytmusic.search_albums("discovery", client=_FakeClient(albums=albums))

    assert [hit.year for hit in result] == ["", ""]
    assert [hit.browse_id for hit in result] == ["b1", "MPREb_7ltM34kr0mH"]


def test_search_albums_skips_without_browse_id():
    albums = [
        {"title": "sin id", "artists": [{"name": "A"}]},
        _ALBUM,
    ]
    result = ytmusic.search_albums("discovery", client=_FakeClient(albums=albums))

    assert len(result) == 1
    assert result[0].browse_id == "MPREb_7ltM34kr0mH"


def test_search_albums_passes_filter_and_limit():
    client = _FakeClient(albums=[])
    ytmusic.search_albums("consulta", client=client)

    assert client.calls == [{"query": "consulta", "filter": "albums", "limit": 5}]


def test_search_albums_limits_to_five():
    albums = [dict(_ALBUM, browseId=f"b{index}") for index in range(7)]
    result = ytmusic.search_albums("discovery", client=_FakeClient(albums=albums))

    assert [hit.browse_id for hit in result] == [f"b{index}" for index in range(5)]


def test_search_albums_wraps_non_list_response():
    with pytest.raises(ytmusic.YTMusicError):
        ytmusic.search_albums("q", client=_FakeClient(albums=None))


# --- album_tracks ---------------------------------------------------------


def test_album_tracks_uses_album_artists_when_track_has_none():
    track = {
        "videoId": "FGBhQbmPwH8",
        "title": "One More Time",
        "duration_seconds": 321,
    }
    data = dict(_GET_ALBUM, tracks=[track])
    result = ytmusic.album_tracks("MPREb", client=_FakeClient(album=data))

    assert result[0].artist == "Daft Punk"


def test_album_tracks_skips_without_video_id_and_keeps_order():
    data = {
        "artists": [{"name": "Daft Punk"}],
        "tracks": [
            {"videoId": "uno", "title": "Uno", "artists": [{"name": "A"}]},
            {"title": "sin id"},
            {"videoId": "tres", "title": "Tres", "artists": [{"name": "A"}]},
        ],
    }
    result = ytmusic.album_tracks("MPREb", client=_FakeClient(album=data))

    assert [track.url for track in result] == [
        "https://music.youtube.com/watch?v=uno",
        "https://music.youtube.com/watch?v=tres",
    ]


def test_album_tracks_asks_get_album_with_browse_id():
    client = _FakeClient(album=_GET_ALBUM)
    ytmusic.album_tracks("MPREb_7ltM34kr0mH", client=client)

    assert client.album_calls == ["MPREb_7ltM34kr0mH"]


def test_album_tracks_prefers_audio_playlist():
    album = dict(
        _GET_ALBUM,
        audioPlaylistId="OLAK5uy_abc",
        tracks=[{"videoId": "clip", "title": "Clip", "artists": [{"name": "A"}]}],
    )
    playlist = {
        "tracks": [
            {
                "videoId": "audio1",
                "title": "One More Time",
                "artists": [{"name": "Daft Punk"}],
                "duration_seconds": 321,
            }
        ]
    }
    client = _FakeClient(album=album, playlist=playlist)
    result = ytmusic.album_tracks("MPREb", client=client)

    assert [track.url for track in result] == [
        "https://music.youtube.com/watch?v=audio1"
    ]
    assert client.playlist_calls == [{"playlist_id": "OLAK5uy_abc", "limit": None}]


def test_album_tracks_skips_music_videos():
    album = {
        "artists": [{"name": "A"}],
        "tracks": [
            {
                "videoId": "clip",
                "videoType": "MUSIC_VIDEO_TYPE_OMV",
                "artists": [{"name": "A"}],
            },
            {
                "videoId": "audio",
                "videoType": "MUSIC_VIDEO_TYPE_ATV",
                "artists": [{"name": "A"}],
            },
        ],
    }
    result = ytmusic.album_tracks("MPREb", client=_FakeClient(album=album))

    assert [track.url for track in result] == [
        "https://music.youtube.com/watch?v=audio"
    ]


def test_album_tracks_skips_music_videos_in_audio_playlist():
    album = dict(_GET_ALBUM, audioPlaylistId="OLAK5uy_abc")
    playlist = {
        "tracks": [
            {
                "videoId": "clip",
                "videoType": "MUSIC_VIDEO_TYPE_OMV",
                "artists": [{"name": "A"}],
            },
            {
                "videoId": "audio",
                "videoType": "MUSIC_VIDEO_TYPE_ATV",
                "artists": [{"name": "A"}],
            },
        ]
    }
    client = _FakeClient(album=album, playlist=playlist)
    result = ytmusic.album_tracks("MPREb", client=client)

    assert [track.url for track in result] == [
        "https://music.youtube.com/watch?v=audio"
    ]


def test_album_tracks_audio_playlist_with_only_clips_is_empty():
    album = dict(_GET_ALBUM, audioPlaylistId="OLAK5uy_abc")
    playlist = {
        "tracks": [
            {
                "videoId": "clip",
                "videoType": "MUSIC_VIDEO_TYPE_OMV",
                "artists": [{"name": "A"}],
            }
        ]
    }
    client = _FakeClient(album=album, playlist=playlist)

    assert ytmusic.album_tracks("MPREb", client=client) == []


@pytest.mark.parametrize("playlist", [None, {}, {"tracks": []}])
def test_album_tracks_falls_back_when_playlist_has_no_tracks(playlist):
    album = dict(
        _GET_ALBUM,
        audioPlaylistId="OLAK5uy_abc",
        tracks=[{"videoId": "album1", "title": "Album", "artists": [{"name": "A"}]}],
    )
    client = _FakeClient(album=album, playlist=playlist)
    result = ytmusic.album_tracks("MPREb", client=client)

    assert [track.url for track in result] == [
        "https://music.youtube.com/watch?v=album1"
    ]


def test_album_tracks_falls_back_when_playlist_fails():
    album = dict(
        _GET_ALBUM,
        audioPlaylistId="OLAK5uy_abc",
        tracks=[{"videoId": "album1", "title": "Album", "artists": [{"name": "A"}]}],
    )
    client = _FakeClient(
        album=album, playlist_error=requests.ConnectionError("sin red")
    )
    result = ytmusic.album_tracks("MPREb", client=client)

    assert [track.url for track in result] == [
        "https://music.youtube.com/watch?v=album1"
    ]


# --- errores --------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [KeyError("formato"), requests.ConnectionError("sin red"), TypeError("raro")],
)
def test_search_songs_wraps_client_errors(error):
    client = _FakeClient(search_error=error)
    with pytest.raises(ytmusic.YTMusicError) as excinfo:
        ytmusic.search_songs("q", client=client)

    assert str(excinfo.value) == f"YouTube Music no respondió como se esperaba: {error}"


def test_search_songs_wraps_non_list_response():
    with pytest.raises(ytmusic.YTMusicError):
        ytmusic.search_songs("q", client=_FakeClient(songs=None))


def test_album_tracks_wraps_client_error():
    client = _FakeClient(album_error=requests.ConnectionError("sin red"))
    with pytest.raises(ytmusic.YTMusicError) as excinfo:
        ytmusic.album_tracks("MPREb", client=client)

    assert "no respondió como se esperaba" in str(excinfo.value)


def test_album_tracks_wraps_missing_tracks():
    with pytest.raises(ytmusic.YTMusicError):
        ytmusic.album_tracks("MPREb", client=_FakeClient(album={"title": "X"}))


@pytest.mark.parametrize("album", [None, "no-dict", 42])
def test_album_tracks_wraps_non_dict_response(album):
    with pytest.raises(ytmusic.YTMusicError):
        ytmusic.album_tracks("MPREb", client=_FakeClient(album=album))


# --- cliente interno ------------------------------------------------------


def test_timeout_session_sets_default_timeout(monkeypatch):
    captured: dict = {}

    def fake_request(self, method, url, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(requests.Session, "request", fake_request)
    ytmusic._TimeoutSession().request("GET", "https://example.com")

    assert captured == {"timeout": ytmusic.TIMEOUT_SECONDS}


def test_timeout_session_respects_given_timeout(monkeypatch):
    captured: dict = {}

    def fake_request(self, method, url, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(requests.Session, "request", fake_request)
    ytmusic._TimeoutSession().request("GET", "https://example.com", timeout=3)

    assert captured == {"timeout": 3}


def test_make_client_restores_locale(monkeypatch):
    class _LocaleChangingClient:
        def __init__(self, **kwargs):
            locale.setlocale(locale.LC_ALL, "C")

    monkeypatch.setattr(ytmusic.ytmusicapi, "YTMusic", _LocaleChangingClient)
    before = locale.setlocale(locale.LC_ALL)

    ytmusic._make_client()

    assert locale.setlocale(locale.LC_ALL) == before


def test_shared_client_created_once(monkeypatch):
    calls: list[int] = []

    def fake_make_client():
        calls.append(len(calls))
        return _FakeClient(songs=[], albums=[])

    monkeypatch.setattr(ytmusic, "_make_client", fake_make_client)
    monkeypatch.setattr(ytmusic, "_client", None)

    ytmusic.search_songs("uno")
    ytmusic.search_albums("dos")

    assert len(calls) == 1


# --- fetch_album ----------------------------------------------------------


_ALBUM_DATA = {
    "title": "Discovery",
    "artists": [{"name": "Daft Punk"}, {"name": "Otro"}],
    "year": "2001",
    "thumbnails": [
        {"url": "https://i/peque.jpg", "width": 120, "height": 120},
        {"url": "https://i/grande.jpg", "width": 640, "height": 640},
    ],
    "tracks": [
        {
            "videoId": "uno",
            "title": "One More Time",
            "artists": [{"name": "Daft Punk"}],
            "duration_seconds": 321,
        },
        {
            "title": "No disponible",
            "artists": [{"name": "Daft Punk"}],
            "duration_seconds": 200,
        },
    ],
}


def test_fetch_album_from_olak5uy_resolves_browse_id_and_reads_album():
    client = _FakeClient(album=_ALBUM_DATA, browse_id="MPREb_abc")
    url = "https://music.youtube.com/playlist?list=OLAK5uy_abc"

    release = ytmusic.fetch_album(url, client=client)

    assert client.browse_calls == ["OLAK5uy_abc"]
    assert client.album_calls == ["MPREb_abc"]
    assert release.service == "ytmusic"
    assert release.kind == "album"
    assert release.url == url
    assert release.title == "Discovery"
    assert release.artist == "Daft Punk, Otro"
    assert release.year == "2001"
    assert release.cover_url == "https://i/grande.jpg"


def test_fetch_album_from_mpreb_uses_it_directly():
    client = _FakeClient(album=_ALBUM_DATA)
    url = "https://music.youtube.com/browse/MPREb_abc"

    release = ytmusic.fetch_album(url, client=client)

    assert client.browse_calls == []
    assert client.album_calls == ["MPREb_abc"]
    assert release.title == "Discovery"


def test_fetch_album_tracks_keep_order_and_missing_video_id():
    client = _FakeClient(album=_ALBUM_DATA, browse_id="MPREb_abc")
    release = ytmusic.fetch_album(
        "https://music.youtube.com/playlist?list=OLAK5uy_abc", client=client
    )

    assert len(release.tracks) == 2
    first, second = release.tracks
    assert (first.number, first.title, first.duration) == (1, "One More Time", 321.0)
    assert first.source_url == "https://music.youtube.com/watch?v=uno"
    assert first.source == "ytmusic"
    assert second.number == 2
    assert second.source_url == ""
    assert second.source == ""
    assert second.title == "No disponible"


def test_fetch_album_rejects_a_song_url():
    with pytest.raises(ytmusic.YTMusicError):
        ytmusic.fetch_album("https://music.youtube.com/watch?v=x", client=_FakeClient())


def test_fetch_album_wraps_client_errors():
    client = _FakeClient(album_error=requests.ConnectionError("sin red"), browse_id="MPREb")

    with pytest.raises(ytmusic.YTMusicError) as excinfo:
        ytmusic.fetch_album(
            "https://music.youtube.com/playlist?list=OLAK5uy_abc", client=client
        )

    assert "no respondió como se esperaba" in str(excinfo.value)
