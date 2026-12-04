"""Pruebas del módulo release."""

from dataclasses import FrozenInstanceError

import pytest

from joseante.album import TrackTags, UNKNOWN_ARTIST, UNKNOWN_TITLE
from joseante.release import (
    KIND_ALBUM,
    KIND_PLAYLIST,
    KIND_TRACK,
    SERVICE_BANDCAMP,
    SERVICE_SOUNDCLOUD,
    SERVICE_SPOTIFY,
    SERVICE_YOUTUBE,
    SERVICE_YTMUSIC_ALBUM,
    VARIOUS_ARTISTS,
    Release,
    ReleaseChoice,
    ReleaseTrack,
    artist_candidates,
    default_choice,
    default_playlist_choice,
    detect_service,
    track_tags,
)


def _release(**overrides):
    """Lanzamiento por defecto; los campos se retocan por nombre."""
    data = {
        "service": SERVICE_SPOTIFY,
        "kind": KIND_ALBUM,
        "url": "https://open.spotify.com/album/x",
        "title": "LP",
        "artist": "Band",
        "year": "2012",
        "cover_url": "",
        "tracks": (),
    }
    data.update(overrides)
    return Release(**data)


# --- detect_service -------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://open.spotify.com/album/4aawyAB9vmqN3uQ7FjRGTy?si=x", SERVICE_SPOTIFY),
        ("spotify:track:6Omh", SERVICE_SPOTIFY),
        ("https://play.spotify.com/track/x", SERVICE_SPOTIFY),
        ("https://bonobomusic.bandcamp.com/album/black-sands-remixed", SERVICE_BANDCAMP),
        ("https://BANDCAMP.com/x", SERVICE_BANDCAMP),
        ("https://bandcamp.com/album/x", SERVICE_BANDCAMP),
        ("https://soundcloud.com/a/b", SERVICE_SOUNDCLOUD),
        ("https://m.soundcloud.com/a/b", SERVICE_SOUNDCLOUD),
        ("https://on.soundcloud.com/abc", SERVICE_SOUNDCLOUD),
        ("https://www.soundcloud.com/a/b", SERVICE_SOUNDCLOUD),
        (
            "https://music.youtube.com/playlist?list=OLAK5uy_abc",
            SERVICE_YTMUSIC_ALBUM,
        ),
        (
            "https://music.youtube.com/browse/MPREb_abc?si=x",
            SERVICE_YTMUSIC_ALBUM,
        ),
        ("https://music.youtube.com/watch?v=x", SERVICE_YOUTUBE),
        (
            "https://music.youtube.com/playlist?list=PLusuario",
            SERVICE_YOUTUBE,
        ),
        ("https://www.youtube.com/watch?v=x", SERVICE_YOUTUBE),
        ("", SERVICE_YOUTUBE),
        ("no es url", SERVICE_YOUTUBE),
        ("http://[::1", SERVICE_YOUTUBE),
    ],
)
def test_detect_service(url, expected):
    assert detect_service(url) == expected


def test_detect_service_strips_whitespace_and_www():
    assert detect_service("  https://open.spotify.com/x  ") == SERVICE_SPOTIFY
    assert detect_service("https://www.bandcamp.com/x") == SERVICE_BANDCAMP


def test_detect_service_not_bandcamp_lookalike():
    assert detect_service("https://notbandcamp.com/x") == SERVICE_YOUTUBE
    assert detect_service("https://notsoundcloud.com/x") == SERVICE_YOUTUBE


def test_new_services_are_music():
    from joseante.release import is_music_service

    assert is_music_service(SERVICE_SOUNDCLOUD)
    assert is_music_service(SERVICE_YTMUSIC_ALBUM)
    assert not is_music_service(SERVICE_YOUTUBE)


# --- artist_candidates ----------------------------------------------------


def test_artist_candidates_main_first_then_by_count():
    tracks = (
        ReleaseTrack("a", "Pitbull, Sensato", 1, 0.0),
        ReleaseTrack("b", "Pitbull, TJR", 2, 0.0),
        ReleaseTrack("c", "Pitbull", 3, 0.0),
        ReleaseTrack("d", "pitbull", 4, 0.0),
    )
    release = _release(artist="Pitbull", tracks=tracks)
    assert artist_candidates(release) == [
        ("Pitbull", 2),
        ("Pitbull, Sensato", 1),
        ("Pitbull, TJR", 1),
    ]


def test_artist_candidates_orders_by_count_when_no_main_artist():
    tracks = (
        ReleaseTrack("t", "B", 1, 0.0),
        ReleaseTrack("t", "A", 2, 0.0),
        ReleaseTrack("t", "A", 3, 0.0),
    )
    release = _release(artist="", tracks=tracks)
    assert artist_candidates(release) == [("A", 2), ("B", 1)]


def test_artist_candidates_main_group_kept_even_without_tracks():
    release = _release(artist="Main", tracks=(ReleaseTrack("t", "A", 1, 0.0),))
    assert artist_candidates(release) == [("Main", 0), ("A", 1)]


def test_artist_candidates_empty_without_artists():
    tracks = (ReleaseTrack("t", "   ", 1, 0.0), ReleaseTrack("t", "", 2, 0.0))
    assert artist_candidates(_release(artist="", tracks=tracks)) == []


def test_artist_candidates_ties_keep_first_appearance():
    tracks = (
        ReleaseTrack("t", "B", 1, 0.0),
        ReleaseTrack("t", "A", 2, 0.0),
        ReleaseTrack("t", "b", 3, 0.0),
        ReleaseTrack("t", "a", 4, 0.0),
    )
    release = _release(artist="", tracks=tracks)
    assert artist_candidates(release) == [("B", 2), ("A", 2)]


# --- default_choice -------------------------------------------------------


def test_default_choice_without_candidates_uses_unknown_artist():
    release = _release(artist="", tracks=(), title="  LP ", year=" 2012 ")
    assert default_choice(release) == ReleaseChoice(UNKNOWN_ARTIST, "LP", "2012")


def test_default_choice_uses_first_candidate():
    tracks = (ReleaseTrack("t", "A", 1, 0.0),)
    release = _release(artist="Main", tracks=tracks)
    assert default_choice(release).artist == "Main"


# --- track_tags -----------------------------------------------------------


def test_track_tags_album_numbers_and_uses_common_artist():
    tracks = tuple(
        ReleaseTrack("t", "x", number, 0.0) for number in range(1, 13)
    )
    release = _release(kind=KIND_ALBUM, tracks=tracks)
    track = ReleaseTrack("Título", "Otro", 3, 120.0)
    choice = ReleaseChoice("Banda", "  LP ", " 2012 ")
    tags = track_tags(release, track, choice)
    assert tags == TrackTags("Banda", "Título", "LP", "2012", 3, 12)


def test_track_tags_single_track_has_no_number_or_total():
    release = _release(kind=KIND_TRACK, tracks=(ReleaseTrack("x", "y", 1, 0.0),))
    track = ReleaseTrack("Título", "", 1, 0.0)
    tags = track_tags(release, track, ReleaseChoice("A", "B", ""))
    assert tags.track == 0
    assert tags.total == 0


def test_track_tags_empty_title_uses_unknown_title():
    release = _release(kind=KIND_TRACK)
    tags = track_tags(release, ReleaseTrack("  ", "", 1, 0.0), ReleaseChoice("A", "B", ""))
    assert tags.title == UNKNOWN_TITLE


def test_track_tags_strips_choice_fields():
    release = _release(kind=KIND_TRACK)
    track = ReleaseTrack("Título", "", 1, 0.0)
    tags = track_tags(release, track, ReleaseChoice("  A  ", "  B  ", "  2010  "))
    assert tags.artist == "A"
    assert tags.album == "B"
    assert tags.year == "2010"


# --- dataclasses ----------------------------------------------------------


def test_dataclasses_are_frozen():
    values = [
        (ReleaseTrack("t", "a", 1, 0.0), "title"),
        (_release(), "title"),
        (ReleaseChoice("a", "b", "c"), "album"),
    ]
    for instance, field in values:
        with pytest.raises(FrozenInstanceError):
            setattr(instance, field, "otro")


def test_release_track_stream_url_defaults_empty():
    assert ReleaseTrack("t", "a", 1, 0.0).stream_url == ""


def test_release_track_source_url_and_source_default_empty():
    track = ReleaseTrack("t", "a", 1, 0.0)
    assert track.source_url == ""
    assert track.source == ""


def test_release_track_preview_url_defaults_empty_and_keeps_frozen():
    track = ReleaseTrack("t", "a", 1, 0.0)
    assert track.preview_url == ""
    with pytest.raises(FrozenInstanceError):
        track.preview_url = "https://x/preview"


# --- Ampliación: playlists ------------------------------------------------


def _playlist(**overrides):
    tracks = (
        ReleaseTrack("Uno", "Autor A", 1, 100.0),
        ReleaseTrack("Dos", "  ", 2, 100.0),
    )
    data = {
        "kind": KIND_PLAYLIST,
        "title": "  Mi lista ",
        "artist": "",
        "year": "",
        "tracks": tracks,
    }
    data.update(overrides)
    return _release(**data)


def test_declared_total_defaults_to_zero():
    assert _release().declared_total == 0


def test_playlist_track_keeps_its_artist():
    release = _playlist()
    choice = ReleaseChoice(artist=" Elegido ", album="Mi lista", year="2026")

    tags = track_tags(release, release.tracks[0], choice)

    assert tags == TrackTags(
        artist="Autor A",
        title="Uno",
        album="Mi lista",
        year="2026",
        track=1,
        total=2,
        album_artist="Elegido",
    )


def test_playlist_track_without_artist_is_unknown():
    release = _playlist()
    choice = ReleaseChoice(artist="Elegido", album="L", year="2026")

    tags = track_tags(release, release.tracks[1], choice)

    assert tags.artist == UNKNOWN_ARTIST
    assert tags.track == 2


def test_album_and_track_tags_have_empty_album_artist():
    track = ReleaseTrack("T", "Otro", 3, 1.0)
    choice = ReleaseChoice(artist="Banda", album="LP", year="2012")

    album = track_tags(_release(tracks=(track,)), track, choice)
    single = track_tags(_release(kind=KIND_TRACK, tracks=(track,)), track, choice)

    assert album == TrackTags("Banda", "T", "LP", "2012", 3, 1)
    assert single == TrackTags("Banda", "T", "LP", "2012", 0, 0)
    assert album.album_artist == "" and single.album_artist == ""


def test_default_playlist_choice():
    assert default_playlist_choice(_playlist(), "2026") == ReleaseChoice(
        artist=VARIOUS_ARTISTS, album="Mi lista", year="2026"
    )
    assert VARIOUS_ARTISTS == "Various Artists"
    assert KIND_PLAYLIST == "playlist"
