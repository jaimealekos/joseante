"""Pruebas del módulo album."""

from dataclasses import FrozenInstanceError

import pytest

from joseante.album import (
    MAX_PART_LENGTH,
    TrackTags,
    UNKNOWN_ARTIST,
    UNKNOWN_TITLE,
    album_folder_name,
    artist_candidates,
    sanitize_filename_part,
    strip_track_number,
    tags_from_info,
    track_filename,
)


# --- tags_from_info -------------------------------------------------------


def test_tags_youtube_music():
    info = {
        "track": "Song",
        "artist": "Band",
        "album": "LP",
        "upload_date": "20210305",
        "playlist_index": 3,
        "title": "Song",
    }
    expected = TrackTags("Band", "Song", "LP", "2021", 3, 12)
    assert tags_from_info(info, total=12) == expected


def test_artist_from_title_partition():
    info = {"title": "Band - Song (Official Video)", "uploader": "BandVEVO"}
    tags = tags_from_info(info, total=0)
    assert tags.artist == "Band"
    assert tags.title == "Song (Official Video)"


def test_uploader_topic_suffix_removed():
    info = {"title": "Song", "uploader": "Band - Topic"}
    tags = tags_from_info(info, total=0)
    assert tags.artist == "Band"
    assert tags.title == "Song"


def test_title_prefix_removed_when_artist_known():
    info = {"title": "Band - Song", "artist": "Band"}
    tags = tags_from_info(info, total=0)
    assert tags.artist == "Band"
    assert tags.title == "Song"


def test_artists_list_joined():
    info = {"artists": ["A", "B"], "title": "X"}
    assert tags_from_info(info, total=0).artist == "A, B"


def test_empty_info_defaults():
    tags = tags_from_info({}, total=5)
    assert tags == TrackTags(UNKNOWN_ARTIST, UNKNOWN_TITLE, "", "", 0, 5)


def test_album_from_playlist_title_prefix():
    info = {"playlist_title": "Album - Greatest"}
    assert tags_from_info(info, total=0).album == "Greatest"


def test_album_from_playlist_title_strips_full_album_and_artist_prefix():
    info = {
        "playlist_title": "Daft Punk - Alive 1997 full album",
        "artist": "Daft Punk",
    }
    assert tags_from_info(info, total=0).album == "Alive 1997"


@pytest.mark.parametrize(
    ("playlist_title", "expected"),
    [
        ("X (Full Album)", "X"),
        ("X | FULL ALBUM", "X"),
        ("X full album", "X"),
        ("X [Full Album]", "X"),
        ("X - Full Album", "X"),
    ],
)
def test_album_from_playlist_title_strips_full_album_suffix(
    playlist_title, expected
):
    assert tags_from_info({"playlist_title": playlist_title}, total=0).album == expected


def test_album_key_is_not_cleaned():
    info = {"album": "X (Full Album)", "artist": "X"}
    assert tags_from_info(info, total=0).album == "X (Full Album)"


def test_album_from_playlist_title_kept_when_cleaning_empties_it():
    info = {"playlist_title": "Full Album"}
    assert tags_from_info(info, total=0).album == "Full Album"


def test_invalid_year_and_track():
    assert tags_from_info({"upload_date": "2021"}, total=0).year == ""
    assert tags_from_info({"upload_date": None}, total=0).year == ""
    tags = tags_from_info({"playlist_index": True}, total=0)
    assert tags.track == 0
    assert tags_from_info({"playlist_index": "3"}, total=0).track == 0


def test_creator_and_channel_fallbacks():
    assert tags_from_info({"creator": "C"}, total=0).artist == "C"
    assert tags_from_info({"channel": "Ch"}, total=0).artist == "Ch"
    assert tags_from_info({"uploader": "U", "channel": "Ch"}, total=0).artist == "U"


def test_artist_from_title_takes_priority_over_uploader():
    info = {"title": "A - B", "uploader": "VEVO"}
    assert tags_from_info(info, total=0).artist == "A"


def test_non_string_values_treated_as_missing():
    info = {"artist": 7, "title": 9, "album": 1}
    tags = tags_from_info(info, total=0)
    assert tags.artist == UNKNOWN_ARTIST
    assert tags.title == UNKNOWN_TITLE
    assert tags.album == ""


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("01. Intro", "Intro"),
        ("3) X", "X"),
        ("1999", "1999"),
        ("99 Luftballons", "99 Luftballons"),
    ],
)
def test_title_strips_leading_track_number(title, expected):
    assert tags_from_info({"title": title}, total=0).title == expected


def test_title_strips_track_number_after_artist_partition():
    info = {"title": "Daft Punk - 01. Intro / Short Circuit"}
    assert tags_from_info(info, total=0).title == "Intro / Short Circuit"


# --- artista común del álbum (parámetro artist) ---------------------------


def test_artist_override_sets_artist_and_keeps_own_title_cleaning():
    info = {"artist": "Otro", "title": "Otro - Canción"}
    tags = tags_from_info(info, total=3, artist="Común")
    assert tags.artist == "Común"
    assert tags.title == "Canción"


def test_artist_override_strips_whitespace():
    tags = tags_from_info({"artist": "A", "title": "T"}, total=0, artist="  Común  ")
    assert tags.artist == "Común"


def test_artist_override_cleans_playlist_with_chosen_artist():
    info = {"playlist_title": "Común - Disco full album"}
    assert tags_from_info(info, total=0, artist="Común").album == "Disco"


def test_artist_override_falls_back_to_detected_for_album():
    info = {"artist": "Detectado", "playlist_title": "Detectado - Disco"}
    assert tags_from_info(info, total=0, artist="Común").album == "Disco"


def test_empty_artist_override_keeps_detected_behaviour():
    info = {"artist": "Detectado", "title": "T"}
    assert tags_from_info(info, total=0, artist="   ").artist == "Detectado"
    assert tags_from_info(info, total=0, artist=None).artist == "Detectado"


# --- artist_candidates ----------------------------------------------------


def test_artist_candidates_groups_by_casefold_and_orders_by_count():
    tags = [
        TrackTags("Daft Punk", "x", "", "", 0, 0),
        TrackTags("daft punk", "y", "", "", 0, 0),
        TrackTags(UNKNOWN_ARTIST, "z", "", "", 0, 0),
        TrackTags("Thomas Bangalter", "w", "", "", 0, 0),
    ]
    assert artist_candidates(tags) == [("Daft Punk", 2), ("Thomas Bangalter", 1)]


def test_artist_candidates_ties_keep_first_appearance():
    tags = [
        TrackTags("B", "x", "", "", 0, 0),
        TrackTags("A", "y", "", "", 0, 0),
        TrackTags("b", "z", "", "", 0, 0),
        TrackTags("a", "w", "", "", 0, 0),
    ]
    assert artist_candidates(tags) == [("B", 2), ("A", 2)]


def test_artist_candidates_empty_without_known_artists():
    tags = [
        TrackTags(UNKNOWN_ARTIST, "x", "", "", 0, 0),
        TrackTags("   ", "y", "", "", 0, 0),
    ]
    assert artist_candidates(tags) == []


# --- TrackTags ------------------------------------------------------------


def test_track_tags_is_frozen():
    tags = TrackTags("A", "T", "", "", 0, 0)
    with pytest.raises(FrozenInstanceError):
        tags.artist = "B"


# --- sanitize_filename_part ----------------------------------------------


def test_sanitize_invalid_and_quotes():
    assert sanitize_filename_part('AC/DC: "Live"?') == "AC_DC_ _Live__"


def test_sanitize_only_punctuation_is_fallback():
    assert sanitize_filename_part("  ...  ") == "_"


def test_sanitize_truncates_to_max_length():
    assert len(sanitize_filename_part("x" * 200)) <= MAX_PART_LENGTH


def test_sanitize_truncation_strips_trailing_dot_or_space():
    cleaned = sanitize_filename_part("a" * 79 + ". b")
    assert len(cleaned) <= MAX_PART_LENGTH
    assert not cleaned.endswith((".", " "))


def test_sanitize_collapses_whitespace_and_control_chars():
    assert sanitize_filename_part("a\t\tb\nc") == "a__b_c"
    assert sanitize_filename_part("a   b") == "a b"


def test_sanitize_empty_string():
    assert sanitize_filename_part("") == "_"


# --- track_filename -------------------------------------------------------


def test_track_filename_with_number():
    tags = TrackTags("Band", "Song", "LP", "2021", 3, 12)
    assert track_filename(tags) == "03 - Band - Song.mp3"


def test_track_filename_three_digits_when_total_big():
    tags = TrackTags("Band", "Song", "", "", 7, 120)
    assert track_filename(tags).startswith("007 - ")


def test_track_filename_wide_at_exactly_100():
    tags = TrackTags("Band", "Song", "", "", 7, 100)
    assert track_filename(tags).startswith("007 - ")


def test_track_filename_narrow_at_99():
    tags = TrackTags("Band", "Song", "", "", 7, 99)
    assert track_filename(tags).startswith("07 - ")


def test_track_filename_without_number():
    tags = TrackTags("Artista", "Título", "", "", 0, 0)
    assert track_filename(tags) == "Artista - Título.mp3"


def test_track_filename_sanitizes_artist_and_title():
    tags = TrackTags('AC/DC: "Live"?', "T?", "", "", 1, 0)
    assert track_filename(tags) == "01 - AC_DC_ _Live__ - T_.mp3"


# --- album_folder_name ----------------------------------------------------


def test_album_folder_name_full():
    tags = TrackTags("Daft Punk", "x", "Alive 1997", "2014", 1, 7)
    assert album_folder_name(tags) == "Daft Punk - 2014 - Alive 1997"


def test_album_folder_name_omits_empty_year():
    tags = TrackTags("Daft Punk", "x", "Alive 1997", "", 1, 7)
    assert album_folder_name(tags) == "Daft Punk - Alive 1997"


def test_album_folder_name_omits_empty_album():
    tags = TrackTags("Daft Punk", "x", "", "2014", 1, 7)
    assert album_folder_name(tags) == "Daft Punk - 2014"


def test_album_folder_name_only_artist_when_rest_empty():
    tags = TrackTags("Daft Punk", "x", "", "", 1, 7)
    assert album_folder_name(tags) == "Daft Punk"


def test_album_folder_name_sanitizes_parts():
    tags = TrackTags('AC/DC: "Live"?', "x", "Back/In:Black", "2014", 1, 0)
    assert album_folder_name(tags) == "AC_DC_ _Live__ - 2014 - Back_In_Black"


# --- Ampliación: FLAC y artista del álbum ---------------------------------


def _folder_tags(**overrides):
    data = {
        "artist": "Banda",
        "title": "x",
        "album": "Nombre",
        "year": "2026",
        "track": 1,
        "total": 7,
    }
    data.update(overrides)
    return TrackTags(**data)


def test_album_artist_defaults_empty_and_goes_last():
    tags = TrackTags("A", "T", "L", "2021", 1, 2, "VA")
    assert tags.album_artist == "VA"
    assert _folder_tags().album_artist == ""


def test_track_filename_with_flac_extension():
    assert track_filename(_folder_tags(), ".flac") == "01 - Banda - x.flac"
    assert track_filename(_folder_tags(track=0), ext=".flac") == "Banda - x.flac"


def test_track_filename_extension_defaults_to_mp3():
    assert track_filename(_folder_tags()) == "01 - Banda - x.mp3"


def test_album_folder_uses_album_artist():
    tags = _folder_tags(album_artist="Various Artists")
    assert album_folder_name(tags) == "Various Artists - 2026 - Nombre"


def test_album_folder_empty_album_artist_uses_artist():
    assert album_folder_name(_folder_tags()) == "Banda - 2026 - Nombre"


def test_album_folder_flac_adds_suffix():
    tags = _folder_tags(album_artist="Various Artists")
    assert album_folder_name(tags, flac=True) == (
        "Various Artists - 2026 - Nombre [FLAC]"
    )


def test_album_folder_flac_without_year():
    tags = _folder_tags(year="", album_artist="VA")
    assert album_folder_name(tags, flac=True) == "VA - Nombre [FLAC]"
    assert album_folder_name(tags) == "VA - Nombre"


def test_album_folder_flac_suffix_not_cut_by_max_length():
    tags = _folder_tags(album="x" * 200)
    plain = album_folder_name(tags)
    assert plain.endswith("x" * MAX_PART_LENGTH)
    assert album_folder_name(tags, flac=True) == plain + " [FLAC]"


def test_strip_track_number_is_public():
    assert strip_track_number("01. Intro") == "Intro"
    assert strip_track_number("99 Luftballons") == "99 Luftballons"
    assert strip_track_number("1999") == "1999"
