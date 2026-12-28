"""Pruebas del módulo ytmatch."""

import threading

import pytest

from joseante import ytmatch
from joseante.proc import ProcessResult, ProcessTimeoutError
from joseante.trackmatch import SOURCE_SOUNDCLOUD, SOURCE_YOUTUBE, Candidate
from joseante.ytmatch import (
    PREFIX_SOUNDCLOUD,
    PREFIX_YOUTUBE,
    WATCH_URL,
    MatchError,
    parse_candidates,
    search,
)


def test_parse_youtube_builds_watch_url():
    line = "abc\t205\tPitbull\twhatever\ttitulo"

    [candidate] = parse_candidates([line], PREFIX_YOUTUBE)

    assert candidate == Candidate(
        source=SOURCE_YOUTUBE,
        url=WATCH_URL.format(id="abc"),
        title="titulo",
        artist="Pitbull",
        duration=205.0,
    )


def test_parse_youtube_na_duration_is_zero():
    line = "abc\tNA\tCanal\thttps://x\ttitulo"

    [candidate] = parse_candidates([line], PREFIX_YOUTUBE)

    assert candidate.duration == 0.0


@pytest.mark.parametrize("raw", ["nan", "inf", "-inf", "x1"])
def test_parse_non_numeric_or_non_finite_duration_is_zero(raw):
    line = f"abc\t{raw}\tCanal\thttps://x\ttitulo"

    [candidate] = parse_candidates([line], PREFIX_YOUTUBE)

    assert candidate.duration == 0.0


def test_parse_youtube_keeps_tabs_in_title():
    line = "abc\t12\tCanal\thttps://x\ttit\tcon\ttabs"

    [candidate] = parse_candidates([line], PREFIX_YOUTUBE)

    assert candidate.title == "tit\tcon\ttabs"


def test_parse_youtube_na_channel_is_empty():
    line = "abc\t12\tNA\thttps://x\ttitulo"

    [candidate] = parse_candidates([line], PREFIX_YOUTUBE)

    assert candidate.artist == ""


def test_parse_ignores_empty_short_and_na_id_lines():
    lines = [
        "",
        "abc\t12\tC",  # menos de 5 campos
        "NA\t12\tC\thttps://x\ttitulo",
        "\t12\tC\thttps://x\ttitulo",
        "ok\t12\tC\thttps://x\ttitulo",
    ]

    [candidate] = parse_candidates(lines, PREFIX_YOUTUBE)

    assert candidate.url == WATCH_URL.format(id="ok")


def test_parse_soundcloud_keeps_url_and_source():
    line = "id\t180\tArtista\thttps://api.soundcloud.com/tracks/999\ttitulo"

    [candidate] = parse_candidates([line], PREFIX_SOUNDCLOUD)

    assert candidate.url == "https://api.soundcloud.com/tracks/999"
    assert candidate.source == SOURCE_SOUNDCLOUD


def test_parse_soundcloud_ignores_non_http_url():
    line = "id\t180\tArtista\t/tracks/999\ttitulo"

    assert parse_candidates([line], PREFIX_SOUNDCLOUD) == []


def test_parse_soundcloud_ignores_na_id():
    line = "NA\t180\tArtista\thttps://api.soundcloud.com/tracks/999\ttitulo"

    assert parse_candidates([line], PREFIX_SOUNDCLOUD) == []


def test_search_passes_command_and_timeout(monkeypatch):
    calls = []

    def spy(args, **kwargs):
        calls.append((args, kwargs))
        return ProcessResult(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ytmatch.proc, "run_streaming", spy)

    search(PREFIX_YOUTUBE, "Band - Song")

    args, kwargs = calls[0]
    assert "--flat-playlist" in args
    assert args[-1] == "ytsearch8:Band - Song"
    assert kwargs["timeout"] == ytmatch.SEARCH_TIMEOUT
    assert kwargs["cancel"] is None


def test_search_uses_given_yt_dlp_binary(monkeypatch):
    calls = []

    def spy(args, **kwargs):
        calls.append(args)
        return ProcessResult(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ytmatch.proc, "run_streaming", spy)

    search(PREFIX_YOUTUBE, "Song", yt_dlp="C:/bin/yt-dlp.exe")

    assert calls[0][0] == "C:/bin/yt-dlp.exe"


def test_search_honours_results_argument(monkeypatch):
    calls = []

    def spy(args, **kwargs):
        calls.append(args)
        return ProcessResult(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ytmatch.proc, "run_streaming", spy)

    search(PREFIX_SOUNDCLOUD, "Song", results=5)

    assert calls[0][-1] == "scsearch5:Song"


def test_search_keeps_candidates_on_failed_returncode(monkeypatch):
    lines = ["bbb\t200\tBand - Topic\thttps://x\tSong"]

    def fake(args, **kwargs):
        for line in lines:
            kwargs["on_line"](line)
        return ProcessResult(returncode=1, stdout="", stderr="aviso")

    monkeypatch.setattr(ytmatch.proc, "run_streaming", fake)

    candidates = search(PREFIX_YOUTUBE, "Song")

    assert [c.url for c in candidates] == [WATCH_URL.format(id="bbb")]


def test_search_failure_without_lines_raises_with_stderr(monkeypatch):
    def fake(*args, **kwargs):
        return ProcessResult(
            returncode=1, stdout="", stderr="ERROR: boom\notra linea\n"
        )

    monkeypatch.setattr(ytmatch.proc, "run_streaming", fake)

    with pytest.raises(MatchError) as excinfo:
        search(PREFIX_YOUTUBE, "Song")

    assert str(excinfo.value) == "La búsqueda en YouTube falló: otra linea"


def test_search_failure_without_lines_and_empty_stderr(monkeypatch):
    monkeypatch.setattr(
        ytmatch.proc,
        "run_streaming",
        lambda *a, **k: ProcessResult(returncode=3, stdout="", stderr=""),
    )

    with pytest.raises(MatchError) as excinfo:
        search(PREFIX_YOUTUBE, "Song")

    assert str(excinfo.value) == "La búsqueda en YouTube falló: código de salida 3"


def test_search_cancelled_raises(monkeypatch):
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(
        ytmatch.proc,
        "run_streaming",
        lambda *a, **k: ProcessResult(returncode=0, stdout="", stderr=""),
    )

    with pytest.raises(MatchError, match="^cancelado$"):
        search(PREFIX_YOUTUBE, "Song", cancel=cancel)


def test_search_timeout_raises(monkeypatch):
    def fake(*args, **kwargs):
        raise ProcessTimeoutError("tarde")

    monkeypatch.setattr(ytmatch.proc, "run_streaming", fake)

    with pytest.raises(MatchError, match="^La búsqueda en SoundCloud tardó demasiado\\.$"):
        search(PREFIX_SOUNDCLOUD, "Song")


def test_search_timeout_with_cancel_active_is_cancelled(monkeypatch):
    cancel = threading.Event()
    cancel.set()

    def fake(*args, **kwargs):
        raise ProcessTimeoutError("tarde")

    monkeypatch.setattr(ytmatch.proc, "run_streaming", fake)

    with pytest.raises(MatchError, match="^cancelado$"):
        search(PREFIX_YOUTUBE, "Song", cancel=cancel)


def test_search_missing_yt_dlp_raises(monkeypatch):
    def fake(*args, **kwargs):
        raise FileNotFoundError("no está")

    monkeypatch.setattr(ytmatch.proc, "run_streaming", fake)

    with pytest.raises(
        MatchError,
        match="^No se encontró yt-dlp\\. Ponlo en el PATH o junto al programa\\.$",
    ):
        search(PREFIX_YOUTUBE, "Song")


def test_search_unknown_prefix_raises_value_error(monkeypatch):
    monkeypatch.setattr(
        ytmatch.proc,
        "run_streaming",
        lambda *a, **k: ProcessResult(returncode=0, stdout="", stderr=""),
    )

    with pytest.raises(ValueError):
        search("badsearch", "Song")
