"""Pruebas del módulo soundcloud: JSON de yt-dlp, sin red."""

import json
from pathlib import Path

import pytest

from joseante import soundcloud
from joseante.proc import ProcessResult
from joseante.release import KIND_ALBUM, KIND_TRACK
from joseante.soundcloud import SoundCloudError, fetch_release
from joseante.trackmatch import SOURCE_SOUNDCLOUD

_FIXTURES = Path(__file__).parent / "fixtures"
_SET_URL = "https://soundcloud.com/dj-ejemplo/sets/selected-works"
_TRACK_URL = "https://soundcloud.com/artista-x/cancion-y"


def _fixture(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


def _run(stdout: str = "", *, returncode: int = 0, stderr: str = ""):
    """Ejecutor falso que devuelve el resultado indicado y anota los argumentos."""
    calls: list[list[str]] = []

    def run(args):
        calls.append(list(args))
        return ProcessResult(returncode, stdout, stderr)

    return run, calls


def _payload(data: dict) -> str:
    return json.dumps(data)


# --- set ------------------------------------------------------------------


def test_set_fixture_metadata_and_tracks():
    run, calls = _run(_fixture("soundcloud_set.json"))

    release = fetch_release(_SET_URL, run=run)

    assert calls == [["yt-dlp", "-J", _SET_URL]]
    assert release.service == "soundcloud"
    assert release.kind == KIND_ALBUM
    assert release.url == _SET_URL
    assert release.title == "Selected Works"
    assert release.artist == "DJ Ejemplo"
    assert release.year == "2019"
    assert release.cover_url == "https://i1.sndcdn.com/artworks-large.jpg"


def test_set_fixture_splits_artist_from_title_and_keeps_source_url():
    release = fetch_release(_SET_URL, run=_run(_fixture("soundcloud_set.json"))[0])

    assert len(release.tracks) == 2
    first, second = release.tracks
    assert (first.artist, first.title) == ("DJ Ejemplo", "Primera")
    assert first.number == 1
    assert first.duration == pytest.approx(215.5)
    assert first.source_url == "https://soundcloud.com/dj-ejemplo/primera"
    assert first.source == SOURCE_SOUNDCLOUD
    assert (second.artist, second.title) == ("Otro Artista", "Segunda sin artista")
    assert second.number == 2
    assert second.source_url == "https://soundcloud.com/otro-artista/segunda"


# --- pista suelta ---------------------------------------------------------


def test_track_fixture_is_a_single_track():
    release = fetch_release(_TRACK_URL, run=_run(_fixture("soundcloud_track.json"))[0])

    assert release.kind == KIND_TRACK
    assert release.title == "Canción Y"
    assert release.artist == "Artista X"
    assert release.year == "2021"
    assert release.cover_url == "https://i1.sndcdn.com/cancion-y.jpg"
    assert len(release.tracks) == 1
    track = release.tracks[0]
    assert (track.artist, track.title) == ("Artista X", "Canción Y")
    assert track.number == 1
    assert track.duration == pytest.approx(184.2)
    assert track.source_url == _TRACK_URL
    assert track.source == SOURCE_SOUNDCLOUD


# --- casos límite del parser ---------------------------------------------


def test_year_falls_back_to_upload_date():
    payload = _payload({"title": "Uno", "upload_date": "20200102"})
    release = soundcloud._parse_json(json.loads(payload), _TRACK_URL)
    assert release.year == "2020"


def test_cover_falls_back_to_thumbnail_and_defaults_empty():
    with_thumbnail = soundcloud._parse_json(
        {"title": "Uno", "thumbnail": "https://i/uno.jpg"}, _TRACK_URL
    )
    without = soundcloud._parse_json({"title": "Uno"}, _TRACK_URL)
    assert with_thumbnail.cover_url == "https://i/uno.jpg"
    assert without.cover_url == ""


def test_title_with_several_separators_splits_only_at_the_first():
    release = soundcloud._parse_json(
        {"title": "A - B - C", "uploader": "Subidor"}, _TRACK_URL
    )
    assert release.tracks[0].artist == "A"
    assert release.tracks[0].title == "B - C"


def test_track_without_separator_uses_uploader_as_artist():
    release = soundcloud._parse_json(
        {"title": "Solo un título", "uploader": "Artista"}, _TRACK_URL
    )
    assert release.tracks[0].artist == "Artista"
    assert release.tracks[0].title == "Solo un título"


def test_invalid_duration_is_zero():
    release = soundcloud._parse_json({"title": "Uno", "duration": "mucho"}, _TRACK_URL)
    assert release.tracks[0].duration == 0.0


# --- errores --------------------------------------------------------------


def test_set_without_entries_raises():
    with pytest.raises(SoundCloudError):
        soundcloud._parse_json({"_type": "playlist", "entries": []}, _SET_URL)


def test_yt_dlp_failure_uses_last_stderr_line():
    run, _calls = _run("", returncode=1, stderr="aviso\nNo such set\n")

    with pytest.raises(SoundCloudError) as excinfo:
        fetch_release(_SET_URL, run=run)

    assert "No such set" in str(excinfo.value)


def test_invalid_json_raises():
    run, _calls = _run("no es json")

    with pytest.raises(SoundCloudError) as excinfo:
        fetch_release(_SET_URL, run=run)

    assert str(excinfo.value) == soundcloud.FORMAT_MESSAGE


def test_foreign_url_is_rejected_without_running():
    def boom(args):
        raise AssertionError("no debe ejecutar yt-dlp")

    with pytest.raises(SoundCloudError):
        fetch_release("https://example.com/x", run=boom)
