"""Pruebas del módulo trackmatch."""

import math
from dataclasses import FrozenInstanceError

import pytest

from joseante.trackmatch import (
    LEVEL_DOUBT,
    LEVEL_SURE,
    SOURCE_LABELS,
    SOURCE_SOULSEEK,
    SOURCE_YOUTUBE,
    SOURCE_YTMUSIC,
    AlbumHit,
    Candidate,
    Match,
    build_query,
    classify,
    clean_title,
    first_artist,
    match_album,
    merge,
    norm,
    pick_album,
    rank,
)


def _candidate(**overrides):
    """Candidato por defecto; los campos se retocan por nombre."""
    data = {
        "source": SOURCE_YOUTUBE,
        "url": "https://youtu.be/x",
        "title": "Song",
        "artist": "Band",
        "duration": 200.0,
    }
    data.update(overrides)
    return Candidate(**data)


def _match(url, level, score):
    return Match(_candidate(url=url), level, score, 0.0)


def _classify(track_duration=200.0, candidate_duration=200.0, **overrides):
    return classify(
        _candidate(duration=candidate_duration, **overrides),
        "Band",
        "Song",
        track_duration,
    )


# --- norm -----------------------------------------------------------------


def test_norm_casefold_accents_and_punctuation():
    assert norm("  ¡Día  Día!  ") == "dia dia"


def test_norm_empty():
    assert norm("") == ""


# --- clean_title ----------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Digital Love - 2011 Remaster", "Digital Love"),
        ("Song - 2011 Remaster", "Song"),
        ("Song (feat. X)", "Song"),
        ("Hey - Ho", "Hey - Ho"),
        ("Song - Live", "Song"),
        ("Song - Radio Edit", "Song"),
        ("Blue - Mixed Emotions", "Blue - Mixed Emotions"),
        ("Song (Stereotypes)", "Song (Stereotypes)"),
        ("", ""),
    ],
)
def test_clean_title(title, expected):
    assert clean_title(title) == expected


def test_clean_title_keeps_plain_title():
    assert clean_title("  Digital   Love  ") == "Digital Love"


def test_clean_title_empty_result_returns_original():
    assert clean_title("(feat. X)") == "(feat. X)"


# --- first_artist y build_query ------------------------------------------


def test_first_artist():
    assert first_artist("Daft Punk, X") == "Daft Punk"
    assert first_artist("  Solo  ") == "Solo"
    assert first_artist("") == ""


def test_build_query_examples():
    assert build_query("Daft Punk, X", "Digital Love - 2001 Remaster") == "Daft Punk Digital Love"
    assert (
        build_query("Daft Punk, X", "Digital Love - 2001 Remaster", suffix="audio")
        == "Daft Punk Digital Love audio"
    )


def test_build_query_without_artist():
    assert build_query("", "Digital Love") == "Digital Love"


# --- classify: duración ---------------------------------------------------


def test_classify_sure_within_three_seconds():
    match = _classify(candidate_duration=201.0)
    assert match.level == LEVEL_SURE
    assert match.duration_diff == 1.0


def test_classify_doubt_between_three_and_eight_seconds():
    assert _classify(candidate_duration=205.0).level == LEVEL_DOUBT


def test_classify_discarded_beyond_eight_seconds():
    assert _classify(candidate_duration=209.0) is None


def test_classify_unknown_duration_is_doubt_with_inf():
    match = _classify(candidate_duration=0.0)
    assert match.level == LEVEL_DOUBT
    assert match.duration_diff == math.inf


# --- classify: palabras prohibidas ---------------------------------------


def test_classify_forbidden_word_discards():
    assert classify(_candidate(title="Song Live"), "Band", "Song", 200.0) is None


def test_classify_forbidden_word_present_in_track_is_kept():
    match = classify(_candidate(title="Song (Live)"), "Band", "Song - Live", 200.0)
    assert match is not None


# --- classify: título ----------------------------------------------------


def test_classify_half_title_words_is_doubt():
    match = classify(_candidate(title="Digital"), "Band", "Digital Love", 200.0)
    assert match.level == LEVEL_DOUBT


def test_classify_less_than_half_title_words_discards():
    assert classify(_candidate(title="One"), "Band", "One Two Three", 200.0) is None


def test_classify_matches_title_words_whole_only():
    assert classify(_candidate(title="Lovely"), "Band", "Love", 200.0) is None
    assert classify(_candidate(title="Love"), "Band", "Lovely", 200.0) is None


def test_classify_empty_title_discards():
    assert classify(_candidate(title="Song"), "Band", "", 200.0) is None


# --- classify: artista y puntuación --------------------------------------


def test_classify_topic_channel_is_sure_and_scores_higher():
    topic = classify(
        _candidate(artist="Daft Punk - Topic", title="Digital Love"),
        "Daft Punk",
        "Digital Love",
        200.0,
    )
    other = classify(
        _candidate(artist="Otro", title="Digital Love"),
        "Daft Punk",
        "Digital Love",
        200.0,
    )
    assert topic.level == LEVEL_SURE
    assert other.level == LEVEL_DOUBT
    assert topic.score > other.score


def test_classify_ytmusic_scores_higher_than_youtube():
    ytmusic = _classify(source=SOURCE_YTMUSIC)
    youtube = _classify(source=SOURCE_YOUTUBE)
    assert ytmusic.score > youtube.score


def test_classify_different_artist_exact_title_is_doubt():
    match = classify(_candidate(artist="Otro"), "Band", "Song", 200.0)
    assert match.level == LEVEL_DOUBT


def test_classify_official_audio_bonus_is_whole_phrase():
    official = _classify(title="Song Official Audio")
    unofficial = _classify(title="Song Unofficial Audio")
    assert official.score == unofficial.score + 2.0


# --- rank ----------------------------------------------------------------


def test_rank_sure_before_doubt_regardless_of_score():
    sure_low = _match("a", LEVEL_SURE, 1.0)
    doubt_high = _match("b", LEVEL_DOUBT, 99.0)
    assert rank([doubt_high, sure_low]) == [sure_low, doubt_high]


def test_rank_by_score_and_stable_on_ties():
    first = _match("a", LEVEL_DOUBT, 5.0)
    second = _match("b", LEVEL_DOUBT, 5.0)
    high = _match("c", LEVEL_DOUBT, 9.0)
    assert rank([first, second, high]) == [high, first, second]


# --- merge ---------------------------------------------------------------


def test_merge_keeps_first_occurrence_of_repeated_url():
    old = [_match("a", LEVEL_DOUBT, 1.0)]
    new = [_match("a", LEVEL_SURE, 9.0), _match("b", LEVEL_SURE, 2.0)]
    result = merge(old, new)
    assert [match.candidate.url for match in result] == ["b", "a"]
    kept = next(match for match in result if match.candidate.url == "a")
    assert kept is old[0]


# --- pick_album ----------------------------------------------------------


def test_pick_album_filters_other_artist_and_title_and_limits():
    hits = [
        AlbumHit("1", "Discovery", "Daft Punk", "2001"),
        AlbumHit("2", "Discovery", "Otro", "2001"),
        AlbumHit("3", "Homework", "Daft Punk", "1997"),
        AlbumHit("4", "Discovery", "Daft Punk", "2001"),
        AlbumHit("5", "Discovery", "Daft Punk", "2001"),
    ]
    assert [hit.browse_id for hit in pick_album(hits, "Daft Punk", "Discovery")] == ["1", "4"]


def test_pick_album_without_artist_keeps_title_matches():
    hits = [AlbumHit("1", "Discovery", "Quien Sea", "2001")]
    assert pick_album(hits, "", "Discovery") == hits


def test_pick_album_artist_normalizing_to_empty_does_not_filter():
    hits = [AlbumHit("1", "Discovery", "Quien Sea", "2001")]
    assert pick_album(hits, ", X", "Discovery") == hits


def test_pick_album_without_title_match_returns_empty():
    hits = [AlbumHit("1", "Homework", "Daft Punk", "1997")]
    assert pick_album(hits, "Daft Punk", "Discovery") == []


# --- match_album ---------------------------------------------------------


def test_match_album_assigns_each_track_its_candidate():
    tracks = [("Band", "One", 100.0), ("Band", "Two", 200.0), ("Band", "Three", 300.0)]
    candidates = [
        Candidate(SOURCE_YOUTUBE, "u3", "Three", "Band", 300.0),
        Candidate(SOURCE_YOUTUBE, "u1", "One", "Band", 100.0),
        Candidate(SOURCE_YOUTUBE, "u2", "Two", "Band", 200.0),
    ]
    result = match_album(tracks, candidates)
    assert [match.candidate.url if match else None for match in result] == ["u1", "u2", "u3"]


def test_match_album_does_not_reuse_candidate():
    tracks = [("Band", "Song", 100.0), ("Band", "Song", 100.0)]
    candidates = [Candidate(SOURCE_YOUTUBE, "u1", "Song", "Band", 100.0)]
    result = match_album(tracks, candidates)
    assert result[0] is not None
    assert result[1] is None


def test_match_album_track_without_valid_candidate_is_none():
    tracks = [("Band", "Song", 100.0)]
    candidates = [_candidate(title="Other", artist="Otro", duration=100.0)]
    assert match_album(tracks, candidates) == [None]


# --- entradas vacías y dataclasses ---------------------------------------


def test_empty_inputs():
    assert rank([]) == []
    assert merge([], []) == []
    assert pick_album([], "a", "b") == []
    assert match_album([], []) == []


def test_dataclasses_are_frozen():
    values = [
        (_candidate(), "title"),
        (_match("a", LEVEL_SURE, 1.0), "score"),
        (AlbumHit("1", "t", "a", "2001"), "title"),
    ]
    for instance, field in values:
        with pytest.raises(FrozenInstanceError):
            setattr(instance, field, "otro")


def test_soulseek_tiene_fuente_y_etiqueta():
    assert SOURCE_SOULSEEK == "soulseek"
    assert SOURCE_LABELS[SOURCE_SOULSEEK] == "Soulseek"


def test_candidate_campos_de_soulseek_por_defecto():
    candidate = _candidate()
    assert candidate.stream_url == ""
    assert candidate.user == ""
    assert candidate.remote_path == ""
    assert candidate.size == -1
    assert candidate.ext == ""
    assert candidate.bitrate == 0
    assert candidate.free is False
    assert candidate.speed == 0
    assert candidate.queue == 0
