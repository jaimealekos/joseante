"""Pruebas del módulo music_job: recorrido completo sin red ni procesos reales."""

import threading
import time
from itertools import count
from pathlib import Path

import pytest

from joseante import finder, jobevents, music_job, release
from joseante.converter import ConversionError
from joseante.cookies import CookieSource
from joseante.downloader import DownloadError, DownloadedItem
from joseante.finder import Resolution, STATUS_DOUBT, STATUS_MISSING, STATUS_SURE
from joseante.music_job import (
    REVIEW_DOUBT,
    REVIEW_FAILED,
    QUEUE_USE_ALTERNATIVE,
    QUEUE_WAIT,
    REVIEW_MISSING,
    MusicRequest,
    PlaylistReply,
    ReviewDecision,
    run_music_job,
)
from joseante.pipeline import JobError
from joseante.progress import StageProgress
from joseante.release import (
    KIND_ALBUM,
    KIND_PLAYLIST,
    KIND_TRACK,
    Release,
    ReleaseChoice,
    ReleaseTrack,
)
from joseante.soulseek import (
    SoulseekError,
    SoulseekSettings,
    TransferState,
)
from joseante.spotify import SpotifyError
from joseante.trackmatch import (
    LEVEL_DOUBT,
    LEVEL_SURE,
    SOURCE_BANDCAMP,
    SOURCE_MANUAL,
    SOURCE_SOULSEEK,
    SOURCE_SOUNDCLOUD,
    SOURCE_YOUTUBE,
    SOURCE_YTMUSIC,
    Candidate,
    Match,
)
from joseante.web import WebError

NO_COOKIES = CookieSource("none", "")
FILE_COOKIES = CookieSource("file", "C:/cookies.txt")


# --- constructores ---------------------------------------------------------


def make_request(tmp_path, **overrides):
    """MusicRequest con valores válidos y los campos que indique la prueba."""
    params = {
        "url": "https://artista.bandcamp.com/album/disco",
        "output_dir": tmp_path / "destino",
        "cookie_source": FILE_COOKIES,
    }
    params.update(overrides)
    return MusicRequest(**params)


def make_track(
    title,
    *,
    artist="Artista",
    number=1,
    duration=180.0,
    stream_url="",
    source_url="",
    source="",
):
    """ReleaseTrack con valores por defecto válidos."""
    return ReleaseTrack(
        title,
        artist,
        number,
        duration,
        stream_url,
        source_url=source_url,
        source=source,
    )


def make_album(
    *, artist="Artista", title="Disco", year="2000", cover_url="", tracks=None
):
    """Release de álbum; 3 pistas por defecto."""
    if tracks is None:
        tracks = (
            make_track("Uno", artist=artist, number=1, duration=180.0),
            make_track("Dos", artist=artist, number=2, duration=200.0),
            make_track("Tres", artist=artist, number=3, duration=220.0),
        )
    return Release(
        service="bandcamp",
        kind=KIND_ALBUM,
        url="https://artista.bandcamp.com/album/disco",
        title=title,
        artist=artist,
        year=year,
        cover_url=cover_url,
        tracks=tuple(tracks),
    )


def make_song(*, artist="Artista", title="Título", service="spotify"):
    """Release de canción suelta (una sola pista, sin número de álbum)."""
    return Release(
        service=service,
        kind=KIND_TRACK,
        url="https://open.spotify.com/track/abcdefghijklmnopqrstuv",
        title="",
        artist=artist,
        year="2021",
        cover_url="",
        tracks=(make_track(title, artist=artist, number=1),),
    )


def make_match(
    source, url, *, level=LEVEL_SURE, title="", artist="", duration=180.0, stream_url=""
):
    """Match de una resolución, con un candidato mínimo."""
    candidate = Candidate(
        source=source,
        url=url,
        title=title,
        artist=artist,
        duration=duration,
        stream_url=stream_url,
    )
    return Match(candidate=candidate, level=level, score=10.0, duration_diff=0.0)


def make_resolution(index, status, matches=()):
    """Resolution con los matches indicados."""
    return Resolution(index=index, status=status, matches=tuple(matches))


def sure(index, *, url=None, source=SOURCE_YOUTUBE, stream_url=""):
    """Resolution segura con un único candidato."""
    url = url if url is not None else f"https://yt/{index}"
    match = make_match(source, url, stream_url=stream_url)
    return make_resolution(index, STATUS_SURE, [match])


def doubt(index, *, url=None, source=SOURCE_YOUTUBE):
    """Resolution dudosa con un candidato."""
    url = url if url is not None else f"https://doubt/{index}"
    match = make_match(source, url, level=LEVEL_DOUBT)
    return make_resolution(index, STATUS_DOUBT, [match])


def missing(index):
    """Resolution sin candidatos."""
    return make_resolution(index, STATUS_MISSING, [])


def manual_candidate(url="https://manual/1"):
    """Candidato pegado a mano (se baja con yt-dlp)."""
    return Candidate(SOURCE_MANUAL, url, title="", artist="", duration=0.0)


# --- dobles ----------------------------------------------------------------


def install_fetch(monkeypatch, fetched=None, *, service="bandcamp", error=None):
    """Sustituye el fetch del servicio; registra las URLs."""
    calls = []

    def fake_fetch(url):
        calls.append(url)
        if error is not None:
            raise error
        return fetched

    targets = {
        "spotify": music_job.spotify,
        "bandcamp": music_job.bandcamp,
        "soundcloud": music_job.soundcloud,
    }
    target = targets[service]
    monkeypatch.setattr(target, "fetch_release", fake_fetch)
    return calls


def install_resolve(monkeypatch, resolutions, *, error=None, progress=True):
    """Sustituye la búsqueda por fuente por resoluciones fijas."""
    calls = []

    class FakeSourceSearch:
        def __init__(self, fetched, choice, *, sources=None, on_warning=None, cancel=None):
            self.cancel = cancel

        def search(self, source, indexes, on_track=None):
            calls.append({"source": source, "indexes": list(indexes)})
            if error is not None:
                raise error
            found = {}
            for index in indexes:
                matches = []
                resolution = resolutions.get(index)
                if resolution is not None:
                    matches = [
                        match
                        for match in resolution.matches
                        if match.candidate.source == source
                    ]
                if matches:
                    found[index] = matches
                if on_track is not None:
                    on_track(index, matches)
            return found

    monkeypatch.setattr(music_job.finder, "SourceSearch", FakeSourceSearch)
    return calls


def install_web(monkeypatch, *, fail_urls=(), error=None, progress=None):
    """Sustituye web.fetch_to_file; crea el destino y registra sus llamadas."""
    calls = []

    def fake_fetch(url, dest, *, on_progress=None, cancel=None, timeout=30):
        dest = Path(dest)
        calls.append({"url": url, "dest": dest, "cancel": cancel})
        if url in fail_urls:
            raise error if error is not None else WebError("sin red")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"datos")
        if on_progress is not None and progress is not None:
            for received, size in progress:
                on_progress(received, size)
        return dest

    monkeypatch.setattr(music_job.web, "fetch_to_file", fake_fetch)
    return calls


def install_preview(monkeypatch, *, error=None):
    """Sustituye make_cover_preview; crea el PNG y registra sus llamadas."""
    calls = []

    def fake_preview(cover, dest_png, **kwargs):
        calls.append({"cover": Path(cover), "dest_png": Path(dest_png)})
        if error is not None:
            raise error
        dest_png = Path(dest_png)
        dest_png.parent.mkdir(parents=True, exist_ok=True)
        dest_png.write_bytes(b"png")
        return dest_png

    monkeypatch.setattr(music_job.converter, "make_cover_preview", fake_preview)
    return calls


def install_download(monkeypatch, *, abr=160, fail_urls=None):
    """Sustituye downloader.download; crea un audio y devuelve un DownloadedItem."""
    calls = []
    failures = fail_urls or {}

    def fake_download(
        url,
        *,
        output_dir,
        cookie_source,
        on_progress,
        audio_only=False,
        playlist=False,
        with_thumbnail=False,
        on_error_retry=None,
        cancel=None,
        yt_dlp="yt-dlp",
    ):
        calls.append(
            {
                "url": url,
                "output_dir": Path(output_dir),
                "cookie_source": cookie_source,
                "audio_only": audio_only,
                "playlist": playlist,
                "cancel": cancel,
            }
        )
        failure = failures.get(url)
        if failure is not None:
            raise failure
        path = Path(output_dir) / f"audio{len(calls)}.webm"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"audio")
        on_progress(StageProgress(fraction=1.0))
        info = {} if abr is None else {"abr": abr}
        return [DownloadedItem(path=path, info=info)]

    monkeypatch.setattr(music_job.downloader, "download", fake_download)
    return calls


def install_convert_to_mp3(monkeypatch, *, error=None):
    """Sustituye convert_to_mp3; crea el MP3 y registra sus argumentos."""
    calls = []

    def fake_convert_to_mp3(
        input_path,
        *,
        output_path,
        bitrate,
        on_progress,
        source_kbps=None,
        tags=None,
        cover=None,
        cancel=None,
        ffmpeg="ffmpeg",
        ffprobe="ffprobe",
    ):
        calls.append(
            {
                "input_path": Path(input_path),
                "output_path": Path(output_path),
                "bitrate": bitrate,
                "source_kbps": source_kbps,
                "tags": tags,
                "cover": cover,
                "cancel": cancel,
            }
        )
        if error is not None:
            raise error
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"mp3")
        on_progress(StageProgress(fraction=1.0))
        return output_path

    monkeypatch.setattr(music_job.converter, "convert_to_mp3", fake_convert_to_mp3)
    return calls


def install_tag_mp3(monkeypatch, *, error=None):
    """Sustituye tag_mp3; crea el MP3 y registra sus argumentos."""
    calls = []

    def fake_tag_mp3(
        input_path,
        *,
        output_path,
        tags,
        cover=None,
        on_progress=None,
        cancel=None,
        ffmpeg="ffmpeg",
    ):
        calls.append(
            {
                "input_path": Path(input_path),
                "output_path": Path(output_path),
                "tags": tags,
                "cover": cover,
                "cancel": cancel,
            }
        )
        if error is not None:
            raise error
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"mp3")
        if on_progress is not None:
            on_progress(StageProgress(fraction=1.0))
        return output_path

    monkeypatch.setattr(music_job.converter, "tag_mp3", fake_tag_mp3)
    return calls


def install_export_cookies(monkeypatch, **_kwargs):
    """Compatibilidad: las cookies ya viajan en la petición."""
    return []


# --- recorrido básico ------------------------------------------------------


def test_bandcamp_album_mixes_stream_and_finder_tracks(monkeypatch, tmp_path):
    tracks = (
        make_track("Uno", number=1),
        make_track("Dos", number=2, stream_url="https://bandcamp/stream"),
        make_track("Tres", number=3),
    )
    fetched = make_album(year="2000", tracks=tracks)
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch, progress=[(128, 256), (256, 256)])
    install_preview(monkeypatch)
    install_download(monkeypatch, abr=160)
    convert_calls = install_convert_to_mp3(monkeypatch)
    tag_calls = install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    resolve_calls = install_resolve(monkeypatch, {1: sure(1), 3: sure(3)})
    notices = []

    result = run_music_job(
        make_request(tmp_path), lambda p: None, on_notice=notices.append
    )

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [
        album_dir / "01 - Artista - Uno.mp3",
        album_dir / "02 - Artista - Dos.mp3",
        album_dir / "03 - Artista - Tres.mp3",
    ]
    assert len(tag_calls) == 1
    assert tag_calls[0]["output_path"] == album_dir / "02 - Artista - Dos.mp3"
    assert len(convert_calls) == 2
    assert all(call["bitrate"] == "max" for call in convert_calls)
    assert all(call["source_kbps"] == 160 for call in convert_calls)
    assert {call["tags"].title for call in convert_calls} == {"Uno", "Tres"}
    sources = [call["source"] for call in resolve_calls]
    youtube_sources = [
        source for source in sources if source in (SOURCE_YTMUSIC, SOURCE_YOUTUBE)
    ]
    assert youtube_sources == [SOURCE_YTMUSIC, SOURCE_YOUTUBE]
    assert set(sources) == {
        SOURCE_YTMUSIC,
        SOURCE_YOUTUBE,
        SOURCE_SOUNDCLOUD,
        SOURCE_BANDCAMP,
    }
    assert (
        "Buscando las pistas en YouTube Music, YouTube, SoundCloud y Bandcamp…"
        in notices
    )
    assert "Pista 1/3: Uno ← YouTube" in notices
    assert "Pista 3/3: Tres ← YouTube" in notices


def test_stream_track_uses_work_file(monkeypatch, tmp_path):
    tracks = (
        make_track("Uno", number=1),
        make_track("Dos", number=2, stream_url="https://bandcamp/stream"),
        make_track("Tres", number=3),
    )
    fetched = make_album(tracks=tracks)
    install_fetch(monkeypatch, fetched)
    web_calls = install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    tag_calls = install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {1: sure(1), 3: sure(3)})

    run_music_job(make_request(tmp_path), lambda p: None)

    stream_calls = [
        call for call in web_calls if call["url"] == "https://bandcamp/stream"
    ]
    assert len(stream_calls) == 1
    assert stream_calls[0]["dest"].name == "002.mp3"
    assert stream_calls[0]["dest"].parent.name.startswith(".joseante-")
    assert tag_calls[0]["input_path"] == stream_calls[0]["dest"]


# --- confirmación ----------------------------------------------------------


def test_album_confirmation_receives_proposal_and_applies_choice(monkeypatch, tmp_path):
    tracks = (
        make_track("Uno", artist="Otro", number=1),
        make_track("Dos", artist="Otro", number=2),
        make_track("Tres", artist="Otro", number=3),
    )
    fetched = make_album(
        artist="Artista", year="2000", cover_url="https://x/cover.jpg", tracks=tracks
    )
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    convert_calls = install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    seen = []

    def on_confirm(proposal):
        seen.append(proposal)
        return ReleaseChoice("Banda X", "Disco", "1999")

    result = run_music_job(
        make_request(tmp_path), lambda p: None, on_confirm=on_confirm
    )

    assert len(seen) == 1
    proposal = seen[0]
    assert proposal.release is fetched
    assert proposal.candidates == release.artist_candidates(fetched)
    assert proposal.choice == release.default_choice(fetched)
    assert proposal.cover_preview is not None
    assert len(convert_calls) == 3
    assert all(call["tags"].artist == "Banda X" for call in convert_calls)
    assert all(call["tags"].album == "Disco" for call in convert_calls)
    assert all(call["tags"].year == "1999" for call in convert_calls)
    album_dir = tmp_path / "destino" / "Banda X - 1999 - Disco"
    assert all(path.parent == album_dir for path in result)


def test_blank_artist_choice_falls_back_to_proposal(monkeypatch, tmp_path):
    fetched = make_album(cover_url="https://x/cover.jpg")
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    convert_calls = install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})

    def on_confirm(proposal):
        return ReleaseChoice("   ", "Otro Álbum", "1990")

    run_music_job(make_request(tmp_path), lambda p: None, on_confirm=on_confirm)

    assert all(call["tags"].artist == "Artista" for call in convert_calls)
    assert all(call["tags"].album == "Otro Álbum" for call in convert_calls)


def test_cover_preview_failure_yields_none(monkeypatch, tmp_path):
    fetched = make_album(cover_url="https://x/cover.jpg")
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch, error=ConversionError("ffmpeg roto"))
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    seen = []

    def on_confirm(proposal):
        seen.append(proposal)
        return proposal.choice

    run_music_job(make_request(tmp_path), lambda p: None, on_confirm=on_confirm)

    assert seen[0].cover_preview is None


def test_album_cancelled_by_confirmation_cleans_work_dir(monkeypatch, tmp_path):
    fetched = make_album(cover_url="https://x/cover.jpg")
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    download_calls = install_download(monkeypatch)
    convert_calls = install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    resolve_calls = install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    request = make_request(tmp_path)

    with pytest.raises(JobError) as excinfo:
        run_music_job(request, lambda p: None, on_confirm=lambda proposal: None)

    assert str(excinfo.value) == "cancelado"
    assert resolve_calls == []
    assert download_calls == []
    assert convert_calls == []
    assert not list(request.output_dir.glob(".joseante-*"))


# --- canción y servicio ----------------------------------------------------


def test_spotify_song_writes_directly(monkeypatch, tmp_path):
    fetched = make_song(artist="Artista", title="Título")
    install_fetch(monkeypatch, fetched, service="spotify")
    install_web(monkeypatch)
    install_download(monkeypatch)
    convert_calls = install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {1: sure(1)})

    request = make_request(
        tmp_path, url="https://open.spotify.com/track/abcdefghijklmnopqrstuv"
    )
    result = run_music_job(
        request,
        lambda p: None,
        on_confirm=lambda proposal: pytest.fail("no debe pedir confirmación"),
    )

    expected = tmp_path / "destino" / "Artista - Título.mp3"
    assert result == [expected]
    assert convert_calls[0]["output_path"] == expected
    assert convert_calls[0]["tags"].track == 0


def test_youtube_url_is_rejected(monkeypatch, tmp_path):
    request = make_request(tmp_path, url="https://www.youtube.com/watch?v=abc")

    with pytest.raises(JobError) as excinfo:
        run_music_job(request, lambda p: None)

    assert "pestaña YouTube" in str(excinfo.value)


def test_spotify_error_becomes_job_error(monkeypatch, tmp_path):
    install_fetch(monkeypatch, service="spotify", error=SpotifyError("datos raros"))
    request = make_request(
        tmp_path, url="https://open.spotify.com/album/abcdefghijklmnopqrstuv"
    )

    with pytest.raises(JobError) as excinfo:
        run_music_job(request, lambda p: None)

    assert str(excinfo.value) == "datos raros"


def test_cover_download_failure_continues_without_cover(monkeypatch, tmp_path):
    fetched = make_album(cover_url="https://x/cover.jpg")
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch, fail_urls={"https://x/cover.jpg"})
    install_preview(monkeypatch)
    install_download(monkeypatch)
    convert_calls = install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    notices = []

    result = run_music_job(
        make_request(tmp_path), lambda p: None, on_notice=notices.append
    )

    assert len(result) == 3
    assert all(call["cover"] is None for call in convert_calls)
    assert "No se pudo bajar la portada; se sigue sin ella." in notices


# --- búsqueda y mensajes ---------------------------------------------------


def test_search_notice_and_summary_literals(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    resolutions = {1: sure(1), 2: doubt(2), 3: missing(3)}
    install_resolve(monkeypatch, resolutions)
    notices = []

    run_music_job(
        make_request(tmp_path),
        lambda p: None,
        on_notice=notices.append,
        on_review=lambda items: None,
    )

    assert (
        "Encontradas 1 de 3 pistas con seguridad; 1 dudosas; 1 sin encontrar."
        in notices
    )
    assert "Hay 2 pistas por revisar." in notices


def test_search_progress_precedes_tracks(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    received = []

    run_music_job(make_request(tmp_path), received.append)

    assert received[0].stage == "search"
    assert received[0].fraction == pytest.approx(0.0)
    assert received[0].message == "Buscando 0/3"
    after_search = next(entry for entry in received if entry.stage != "search")
    assert after_search.fraction >= music_job.SEARCH_WEIGHT
    fractions = [entry.fraction for entry in received]
    assert all(a <= b for a, b in zip(fractions, fractions[1:]))
    assert fractions[-1] == pytest.approx(1.0)


# --- candidatos seguros ----------------------------------------------------


def test_sure_with_two_candidates_falls_back(monkeypatch, tmp_path):
    fetched = make_album(tracks=(make_track("Uno", number=1),))
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch, fail_urls={"https://yt/bad": DownloadError("403")})
    convert_calls = install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    matches = [
        make_match(SOURCE_YOUTUBE, "https://yt/bad"),
        make_match(SOURCE_YOUTUBE, "https://yt/good"),
    ]
    install_resolve(monkeypatch, {1: make_resolution(1, STATUS_SURE, matches)})
    reviews = []

    result = run_music_job(
        make_request(tmp_path), lambda p: None, on_review=reviews.append
    )

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [album_dir / "01 - Artista - Uno.mp3"]
    assert reviews == []
    assert len(convert_calls) == 1


def test_sure_candidate_exhaustion_retries_then_succeeds(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    attempts = []
    failing = {"first": True}

    def fake_download(
        url,
        *,
        output_dir,
        cookie_source,
        on_progress,
        audio_only=False,
        playlist=False,
        with_thumbnail=False,
        on_error_retry=None,
        cancel=None,
        yt_dlp="yt-dlp",
    ):
        attempts.append(url)
        if url.endswith("/2") and failing["first"]:
            failing["first"] = False
            raise DownloadError("403")
        path = Path(output_dir) / f"audio{len(attempts)}.webm"
        path.write_bytes(b"audio")
        on_progress(StageProgress(fraction=1.0))
        return [DownloadedItem(path=path, info={"abr": 160})]

    monkeypatch.setattr(music_job.downloader, "download", fake_download)
    convert_calls = install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    notices = []

    result = run_music_job(
        make_request(tmp_path), lambda p: None, on_notice=notices.append
    )

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [
        album_dir / "01 - Artista - Uno.mp3",
        album_dir / "02 - Artista - Dos.mp3",
        album_dir / "03 - Artista - Tres.mp3",
    ]
    assert not any(text.startswith("Faltan") for text in notices)
    assert {call["tags"].title for call in convert_calls} == {"Uno", "Dos", "Tres"}


def test_sure_failing_twice_becomes_review_failed(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch, fail_urls={"https://yt/2": DownloadError("403")})
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    notices = []
    reviews = []

    result = run_music_job(
        make_request(tmp_path),
        lambda p: None,
        on_notice=notices.append,
        on_review=lambda items: reviews.append(items) or None,
    )

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [
        album_dir / "01 - Artista - Uno.mp3",
        album_dir / "03 - Artista - Tres.mp3",
    ]
    assert "Faltan 1 de 3 pistas (ver arriba)." in notices
    assert len(reviews) == 1
    item = reviews[0][0]
    assert item.reason == REVIEW_FAILED
    assert item.detail == "403"
    assert item.index == 2


def test_all_tracks_failing_raises_job_error(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch, fail_urls={
        "https://yt/1": DownloadError("x"),
        "https://yt/2": DownloadError("x"),
        "https://yt/3": DownloadError("x"),
    })
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})

    with pytest.raises(JobError) as excinfo:
        run_music_job(make_request(tmp_path), lambda p: None)

    assert str(excinfo.value) == "No se pudo bajar ninguna pista."


def test_failed_track_warns_without_review(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch, fail_urls={"https://yt/2": DownloadError("boom")})
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    warnings = []

    result = run_music_job(
        make_request(tmp_path), lambda p: None, on_warning=warnings.append
    )

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [
        album_dir / "01 - Artista - Uno.mp3",
        album_dir / "03 - Artista - Tres.mp3",
    ]
    assert any(
        "Pista 2/3 «Dos» no se pudo bajar: boom" in text for text in warnings
    )
    assert "Faltan 1 de 3 pistas (ver arriba)." in warnings


def test_max_sure_attempts_limits_candidates(monkeypatch, tmp_path):
    fetched = make_album(tracks=(make_track("Uno", number=1),))
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_export_cookies(monkeypatch)
    matches = [
        make_match(SOURCE_YOUTUBE, f"https://yt/c{index}") for index in range(4)
    ]
    install_resolve(monkeypatch, {1: make_resolution(1, STATUS_SURE, matches)})
    attempts = []

    def fake_download(url, **kwargs):
        attempts.append(url)
        raise DownloadError("403")

    monkeypatch.setattr(music_job.downloader, "download", fake_download)

    with pytest.raises(JobError):
        run_music_job(make_request(tmp_path), lambda p: None)

    # El cuarto candidato nunca se prueba: el tope es 3 por fuente.
    assert set(attempts) == {"https://yt/c0", "https://yt/c1", "https://yt/c2"}
    assert "https://yt/c3" not in attempts


def test_sure_candidate_with_stream_uses_tag_mp3(monkeypatch, tmp_path):
    fetched = make_album(tracks=(make_track("Uno", number=1),))
    install_fetch(monkeypatch, fetched)
    web_calls = install_web(monkeypatch)
    install_preview(monkeypatch)
    download_calls = install_download(monkeypatch)
    convert_calls = install_convert_to_mp3(monkeypatch)
    tag_calls = install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    resolution = sure(1, source="bandcamp", stream_url="https://bc/stream")
    install_resolve(monkeypatch, {1: resolution})

    result = run_music_job(make_request(tmp_path), lambda p: None)

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [album_dir / "01 - Artista - Uno.mp3"]
    assert download_calls == []
    assert convert_calls == []
    assert len(tag_calls) == 1
    stream_calls = [call for call in web_calls if call["url"] == "https://bc/stream"]
    assert len(stream_calls) == 1
    assert tag_calls[0]["output_path"] == album_dir / "01 - Artista - Uno.mp3"


def test_bandcamp_finder_candidate_reports_128_kbps(monkeypatch, tmp_path):
    updates = []
    install_events_job(
        monkeypatch,
        make_album(tracks=(make_track("Uno", number=1),)),
        {1: sure(1, source=SOURCE_BANDCAMP, stream_url="https://bc/stream")},
    )

    run_music_job(make_request(tmp_path), no_progress, on_track=updates.append)

    assert updates[-1].phase == jobevents.PHASE_DONE
    assert updates[-1].source == SOURCE_BANDCAMP
    assert updates[-1].bitrate == 128


# --- reintento y actualización ---------------------------------------------


def test_first_download_error_retries_after_update(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    attempts = []
    failing = [True]

    def fake_download(
        url,
        *,
        output_dir,
        cookie_source,
        on_progress,
        audio_only=False,
        playlist=False,
        with_thumbnail=False,
        on_error_retry=None,
        cancel=None,
        yt_dlp="yt-dlp",
    ):
        attempts.append(url)
        if failing[0]:
            failing[0] = False
            raise DownloadError("fallo temporal")
        path = Path(output_dir) / f"audio{len(attempts)}.webm"
        path.write_bytes(b"audio")
        on_progress(StageProgress(fraction=1.0))
        return [DownloadedItem(path=path, info={"abr": 160})]

    monkeypatch.setattr(music_job.downloader, "download", fake_download)
    retries = []

    result = run_music_job(
        make_request(tmp_path),
        lambda p: None,
        on_retry_update=lambda: retries.append(1) or True,
    )

    assert len(result) == 3
    assert retries == [1]
    assert len(attempts) == 4


def test_second_download_error_does_not_update_again(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    attempts = []

    def fake_download(
        url,
        *,
        output_dir,
        cookie_source,
        on_progress,
        audio_only=False,
        playlist=False,
        with_thumbnail=False,
        on_error_retry=None,
        cancel=None,
        yt_dlp="yt-dlp",
    ):
        attempts.append(url)
        if url.endswith("/1") and attempts.count(url) == 1:
            raise DownloadError("primera")
        if url.endswith("/2"):
            raise DownloadError("segunda")
        path = Path(output_dir) / f"audio{len(attempts)}.webm"
        path.write_bytes(b"audio")
        on_progress(StageProgress(fraction=1.0))
        return [DownloadedItem(path=path, info={"abr": 160})]

    monkeypatch.setattr(music_job.downloader, "download", fake_download)
    retries = []
    notices = []

    result = run_music_job(
        make_request(tmp_path),
        lambda p: None,
        on_notice=notices.append,
        on_retry_update=lambda: retries.append(1) or True,
    )

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [
        album_dir / "01 - Artista - Uno.mp3",
        album_dir / "03 - Artista - Tres.mp3",
    ]
    assert retries == [1]
    assert attempts.count("https://yt/1") == 2
    assert attempts.count("https://yt/2") == 1
    assert "https://yt/3" in attempts
    assert "Faltan 1 de 3 pistas (ver arriba)." in notices


def test_cancelled_download_does_not_update_or_retry(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    cancel = threading.Event()
    attempts = []

    def fake_download(
        url,
        *,
        output_dir,
        cookie_source,
        on_progress,
        audio_only=False,
        playlist=False,
        with_thumbnail=False,
        on_error_retry=None,
        cancel=None,
        yt_dlp="yt-dlp",
    ):
        attempts.append(url)
        cancel.set()
        raise DownloadError("sin red")

    monkeypatch.setattr(music_job.downloader, "download", fake_download)
    retries = []

    with pytest.raises(JobError) as excinfo:
        run_music_job(
            make_request(tmp_path),
            lambda p: None,
            on_retry_update=lambda: retries.append(1) or True,
            cancel=cancel,
        )

    assert str(excinfo.value) == "cancelado"
    assert retries == []
    assert len(attempts) == 1


def test_no_second_pass_when_cancelled(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    cancel = threading.Event()
    attempts = []

    def fake_download(
        url,
        *,
        output_dir,
        cookie_source,
        on_progress,
        audio_only=False,
        playlist=False,
        with_thumbnail=False,
        on_error_retry=None,
        cancel=None,
        yt_dlp="yt-dlp",
    ):
        attempts.append(url)
        if url.endswith("/3"):
            cancel.set()
            raise DownloadError("cancelado")
        path = Path(output_dir) / f"audio{len(attempts)}.webm"
        path.write_bytes(b"audio")
        on_progress(StageProgress(fraction=1.0))
        return [DownloadedItem(path=path, info={"abr": 160})]

    monkeypatch.setattr(music_job.downloader, "download", fake_download)
    notices = []

    with pytest.raises(JobError) as excinfo:
        run_music_job(
            make_request(tmp_path),
            lambda p: None,
            on_notice=notices.append,
            cancel=cancel,
        )

    assert str(excinfo.value) == "cancelado"
    assert not any(text.startswith("Reintentando") for text in notices)
    assert attempts.count("https://yt/3") == 1


def test_no_retry_when_cancelled_during_last_track(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    convert_calls = install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    cancel = threading.Event()
    attempts = []

    def fake_download(
        url,
        *,
        output_dir,
        cookie_source,
        on_progress,
        audio_only=False,
        playlist=False,
        with_thumbnail=False,
        on_error_retry=None,
        cancel=None,
        yt_dlp="yt-dlp",
    ):
        attempts.append(url)
        if url.endswith("/1"):
            raise DownloadError("no encontrado")
        if url.endswith("/3"):
            cancel.set()
        path = Path(output_dir) / f"audio{len(attempts)}.webm"
        path.write_bytes(b"audio")
        on_progress(StageProgress(fraction=1.0))
        return [DownloadedItem(path=path, info={"abr": 160})]

    monkeypatch.setattr(music_job.downloader, "download", fake_download)
    notices = []

    with pytest.raises(JobError) as excinfo:
        run_music_job(
            make_request(tmp_path),
            lambda p: None,
            on_notice=notices.append,
            cancel=cancel,
        )

    assert str(excinfo.value) == "cancelado"
    assert not any(text.startswith("Reintentando") for text in notices)
    assert attempts.count("https://yt/3") == 1
    assert {call["tags"].title for call in convert_calls} == {"Dos", "Tres"}


def test_single_song_track_is_retried_once(monkeypatch, tmp_path):
    fetched = make_song(artist="Artista", title="Título")
    install_fetch(monkeypatch, fetched, service="spotify")
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {1: sure(1)})
    attempts = []
    failing = [True]

    def fake_download(
        url,
        *,
        output_dir,
        cookie_source,
        on_progress,
        audio_only=False,
        playlist=False,
        with_thumbnail=False,
        on_error_retry=None,
        cancel=None,
        yt_dlp="yt-dlp",
    ):
        attempts.append(url)
        if failing[0]:
            failing[0] = False
            raise DownloadError("HTTP Error 403: Forbidden")
        path = Path(output_dir) / f"audio{len(attempts)}.webm"
        path.write_bytes(b"audio")
        on_progress(StageProgress(fraction=1.0))
        return [DownloadedItem(path=path, info={"abr": 160})]

    monkeypatch.setattr(music_job.downloader, "download", fake_download)
    notices = []

    result = run_music_job(
        make_request(
            tmp_path, url="https://open.spotify.com/track/abcdefghijklmnopqrstuv"
        ),
        lambda p: None,
        on_notice=notices.append,
    )

    assert result == [tmp_path / "destino" / "Artista - Título.mp3"]
    assert not any(text.startswith("Faltan") for text in notices)


# --- revisión --------------------------------------------------------------


def test_doubt_track_review_decision_downloads(monkeypatch, tmp_path):
    fetched = make_album(tracks=(make_track("Uno", number=1),))
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    download_calls = install_download(monkeypatch)
    convert_calls = install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    resolution = doubt(1)
    install_resolve(monkeypatch, {1: resolution})
    chosen = Candidate(SOURCE_YOUTUBE, "https://yt/chosen", "Uno", "Artista", 180.0)
    seen = []

    def on_review(items):
        seen.append(items)
        return [ReviewDecision(1, chosen)]

    result = run_music_job(
        make_request(tmp_path),
        lambda p: None,
        on_review=on_review,
    )

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [album_dir / "01 - Artista - Uno.mp3"]
    assert not any(call["url"].startswith("https://yt/1") for call in download_calls)
    assert [call["url"] for call in download_calls] == ["https://yt/chosen"]
    assert len(convert_calls) == 1
    assert seen[0][0].reason == REVIEW_DOUBT
    assert seen[0][0].matches == resolution.matches
    assert seen[0][0].artist == "Artista"


def test_missing_track_manual_decision_downloads(monkeypatch, tmp_path):
    fetched = make_album(tracks=(make_track("Uno", number=1),))
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    download_calls = install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {1: missing(1)})
    seen = []

    def on_review(items):
        seen.append(items)
        return [ReviewDecision(1, manual_candidate())]

    result = run_music_job(
        make_request(tmp_path), lambda p: None, on_review=on_review
    )

    assert len(result) == 1
    assert [call["url"] for call in download_calls] == ["https://manual/1"]
    assert seen[0][0].reason == REVIEW_MISSING


def test_decision_none_leaves_track_missing(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {1: sure(1), 2: doubt(2), 3: sure(3)})
    notices = []

    result = run_music_job(
        make_request(tmp_path),
        lambda p: None,
        on_notice=notices.append,
        on_review=lambda items: [ReviewDecision(2, None)],
    )

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [
        album_dir / "01 - Artista - Uno.mp3",
        album_dir / "03 - Artista - Tres.mp3",
    ]
    assert "Hay 1 pista por revisar." in notices
    assert "Faltan 1 de 3 pistas (ver arriba)." in notices


def test_review_returns_none_skips_all_pending(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {1: sure(1), 2: doubt(2), 3: doubt(3)})
    notices = []

    result = run_music_job(
        make_request(tmp_path),
        lambda p: None,
        on_notice=notices.append,
        on_review=lambda items: None,
    )

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [album_dir / "01 - Artista - Uno.mp3"]
    assert "Hay 2 pistas por revisar." in notices
    assert "Faltan 2 de 3 pistas (ver arriba)." in notices


def test_without_on_review_pending_are_skipped(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {1: sure(1), 2: doubt(2), 3: missing(3)})
    notices = []

    result = run_music_job(
        make_request(tmp_path), lambda p: None, on_notice=notices.append
    )

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [album_dir / "01 - Artista - Uno.mp3"]
    assert "Faltan 2 de 3 pistas (ver arriba)." in notices
    assert not any("por revisar" in text for text in notices)


def test_review_failure_warns(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch, fail_urls={"https://yt/2": DownloadError("boom")})
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {1: sure(1), 2: doubt(2), 3: sure(3)})
    warnings = []

    result = run_music_job(
        make_request(tmp_path),
        lambda p: None,
        on_warning=warnings.append,
        on_review=lambda items: [
            ReviewDecision(
                2, Candidate(SOURCE_YOUTUBE, "https://yt/2", "Dos", "Artista", 200.0)
            )
        ],
    )

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [
        album_dir / "01 - Artista - Uno.mp3",
        album_dir / "03 - Artista - Tres.mp3",
    ]
    assert any("Pista 2/3 «Dos» no se pudo bajar: boom" in text for text in warnings)


# --- cancelación -----------------------------------------------------------


def test_cancel_during_first_track_cleans_work_dir(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    cancel = threading.Event()

    def fake_download(url, **kwargs):
        cancel.set()
        raise DownloadError("cancelado")

    monkeypatch.setattr(music_job.downloader, "download", fake_download)
    request = make_request(tmp_path)

    with pytest.raises(JobError) as excinfo:
        run_music_job(request, lambda p: None, cancel=cancel)

    assert str(excinfo.value) == "cancelado"
    assert not list(request.output_dir.glob(".joseante-*"))


def test_cancel_before_start_raises_without_working(monkeypatch, tmp_path):
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(
        music_job.bandcamp,
        "fetch_release",
        lambda url: pytest.fail("no debe leer cancelado"),
    )

    with pytest.raises(JobError) as excinfo:
        run_music_job(make_request(tmp_path), lambda p: None, cancel=cancel)

    assert str(excinfo.value) == "cancelado"


def test_cancel_during_search_propagates_without_review(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {}, error=JobError("cancelado"))
    notices = []
    reviews = []

    with pytest.raises(JobError) as excinfo:
        run_music_job(
            make_request(tmp_path),
            lambda p: None,
            on_notice=notices.append,
            on_review=lambda items: reviews.append(items) or [],
        )

    assert str(excinfo.value) == "cancelado"
    assert reviews == []
    assert (
        "Buscando las pistas en YouTube Music, YouTube, SoundCloud y Bandcamp…"
        in notices
    )


# --- cookies ---------------------------------------------------------------


def test_cookie_source_from_request_reaches_download(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    download_calls = install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})

    run_music_job(
        make_request(tmp_path, cookie_source=FILE_COOKIES), lambda p: None
    )

    assert download_calls[0]["cookie_source"] == FILE_COOKIES


# --- avisos y progreso -----------------------------------------------------


def test_album_notice_omits_empty_year(monkeypatch, tmp_path):
    fetched = make_album(year="")
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    notices = []

    run_music_job(make_request(tmp_path), lambda p: None, on_notice=notices.append)

    assert "Artista — Disco, 3 pistas." in notices


def test_stream_failure_uses_on_warning_when_given(monkeypatch, tmp_path):
    tracks = (
        make_track("Uno", number=1, stream_url="https://stream/bad"),
        make_track("Dos", number=2),
    )
    fetched = make_album(tracks=tracks)
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch, fail_urls={"https://stream/bad"})
    install_preview(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {2: sure(2)})
    notices = []
    warnings = []

    result = run_music_job(
        make_request(tmp_path),
        lambda p: None,
        on_notice=notices.append,
        on_warning=warnings.append,
    )

    album_dir = tmp_path / "destino" / "Artista - 2000 - Disco"
    assert result == [album_dir / "02 - Artista - Dos.mp3"]
    assert any("Pista 1/2 «Uno» no se pudo bajar" in text for text in warnings)
    assert "Faltan 1 de 2 pistas (ver arriba)." in warnings
    assert not any("no se pudo" in text or "Faltan" in text for text in notices)


def test_song_progress_has_empty_message(monkeypatch, tmp_path):
    fetched = make_song(artist="Artista", title="Título")
    install_fetch(monkeypatch, fetched, service="spotify")
    install_web(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {1: sure(1)})
    received = []

    run_music_job(
        make_request(
            tmp_path, url="https://open.spotify.com/track/abcdefghijklmnopqrstuv"
        ),
        received.append,
    )

    track_messages = [e.message for e in received if e.stage != "search"]
    assert track_messages
    assert all(message == "" for message in track_messages)


def test_progress_is_monotonic_and_finishes_at_one(monkeypatch, tmp_path):
    fetched = make_album()
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {i: sure(i) for i in (1, 2, 3)})
    received = []

    run_music_job(make_request(tmp_path), received.append)

    fractions = [entry.fraction for entry in received]
    assert all(a <= b for a, b in zip(fractions, fractions[1:]))
    assert fractions[-1] == pytest.approx(1.0)
    messages = [entry.message for entry in received]
    assert "Pista 2/3" in messages
    assert {"search", "download", "mp3"} <= {entry.stage for entry in received}


def test_stream_download_reports_speed(monkeypatch, tmp_path):
    tracks = (make_track("Uno", number=1, stream_url="https://bandcamp/stream"),)
    fetched = make_album(tracks=tracks)
    install_fetch(monkeypatch, fetched)
    install_web(monkeypatch, progress=[(100, 200), (200, 200)])
    install_preview(monkeypatch)
    install_tag_mp3(monkeypatch)
    received = []

    clock = {"now": 0.0}

    def fake_monotonic():
        clock["now"] += 1.0
        return clock["now"]

    monkeypatch.setattr(music_job.time, "monotonic", fake_monotonic)

    run_music_job(make_request(tmp_path), received.append)

    downloads = [entry for entry in received if entry.stage == "download"]
    assert downloads
    assert all(entry.eta == float("inf") for entry in downloads)
    assert all(entry.speed > 0 for entry in downloads)
    fractions = [entry.fraction for entry in received]
    assert all(a <= b for a, b in zip(fractions, fractions[1:]))


# --- Ampliación: playlist, Soulseek y [FLAC] (2026-11) ----------------------

SPOTIFY_PLAYLIST_URL = "https://open.spotify.com/playlist/abcdefghijklmnopqrstuv"
SETTINGS = SoulseekSettings(user="yo", password="clave", wait_seconds=30)
WITH_SOULSEEK = (SOURCE_SOULSEEK, SOURCE_YOUTUBE)


def make_playlist(*, declared_total=0, cover_url=""):
    """Release de playlist con 3 pistas de artistas distintos."""
    return Release(
        service="spotify",
        kind=KIND_PLAYLIST,
        url=SPOTIFY_PLAYLIST_URL,
        title="Mi lista",
        artist="",
        year="",
        cover_url=cover_url,
        tracks=(
            make_track("Uno", artist="Ana", number=1),
            make_track("Dos", artist="Beto", number=2),
            make_track("Tres", artist="Cris", number=3),
        ),
        declared_total=declared_total,
    )


def slsk_candidate(name, *, ext=".flac"):
    """Candidato de Soulseek; `name` elige el plan del cliente falso."""
    return Candidate(
        source=SOURCE_SOULSEEK,
        url=f"slsk://par/{name}",
        title=name,
        artist="Artista",
        duration=180.0,
        user="par",
        remote_path=name,
        size=1000,
        ext=ext,
    )


def slsk_sure(index, *names, ext=".flac"):
    """Resolution segura con candidatos de Soulseek."""
    return make_resolution(
        index,
        STATUS_SURE,
        [
            Match(slsk_candidate(name, ext=ext), LEVEL_SURE, 10.0, 0.0)
            for name in (names or (f"s{index}",))
        ],
    )


class FakeTransfer:
    """Descarga falsa: terminada desde el principio, o atascada con `stuck`."""

    def __init__(self, local, error=None, stuck=False):
        self._local = local
        self._error = error
        self._stuck = stuck
        self.cancelled = False

    def finished(self):
        return not self._stuck

    def state(self):
        return TransferState("transfiriendo", 0, 1000, 0, 0, "")

    def cancel(self):
        self.cancelled = True

    def result(self):
        if self._error is not None:
            raise self._error
        self._local.write_bytes(b"audio")
        return self._local


class FakeSlskClient:
    """`SoulseekClient` falso; `errors` da una lista de errores por `remote_path`."""

    def __init__(self, settings, errors=None, stuck=()):
        self.settings = settings
        self.errors = errors or {}
        self.stuck = stuck
        self.closed = 0
        self.started = []
        self.transfers = []

    def start_download(self, user, path, local, size):
        self.started.append({"user": user, "path": path, "local": local, "size": size})
        queued = self.errors.get(path)
        error = queued.pop(0) if queued else None
        transfer = FakeTransfer(local, error, stuck=path in self.stuck)
        self.transfers.append(transfer)
        return transfer

    def close(self):
        self.closed += 1


def install_slsk_client(monkeypatch, *, errors=None, stuck=()):
    """Sustituye SoulseekClient; devuelve la lista de clientes creados."""
    created = []

    def build(settings):
        created.append(FakeSlskClient(settings, errors, stuck))
        return created[-1]

    monkeypatch.setattr(music_job.soulseek, "SoulseekClient", build)
    return created


def install_tag_audio(monkeypatch, *, error=None):
    """Sustituye tag_audio; crea la salida y registra sus argumentos."""
    calls = []

    def fake_tag_audio(
        input_path, *, output_path, tags, cover=None, on_progress=None, cancel=None
    ):
        calls.append(
            {
                "input_path": Path(input_path),
                "output_path": Path(output_path),
                "tags": tags,
                "cover": cover,
            }
        )
        if error is not None:
            raise error
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"audio")
        if on_progress is not None:
            on_progress(StageProgress(fraction=1.0))
        return output_path

    monkeypatch.setattr(music_job.converter, "tag_audio", fake_tag_audio)
    return calls


def install_soulseek_job(monkeypatch, fetched, resolutions, *, errors=None, stuck=()):
    """Dobles de un trabajo con Soulseek; devuelve clientes y llamadas de etiquetado."""
    install_fetch(monkeypatch, fetched, service="spotify")
    install_resolve(monkeypatch, resolutions)
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_tag_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    return (
        install_slsk_client(monkeypatch, errors=errors, stuck=stuck),
        install_tag_audio(monkeypatch),
    )


def soulseek_request(tmp_path, **overrides):
    """Petición de Spotify con Soulseek activo y cuenta."""
    params = {
        "url": SPOTIFY_PLAYLIST_URL,
        "source_order": WITH_SOULSEEK,
        "soulseek": SETTINGS,
    }
    params.update(overrides)
    return make_request(tmp_path, **params)


def all_flac(count=3):
    """Resoluciones de `count` pistas seguras en Soulseek."""
    return {index: slsk_sure(index) for index in range(1, count + 1)}


def no_progress(progress):
    """Receptor de progreso que no comprueba nada."""


def test_request_defaults_to_finder_order_without_soulseek(tmp_path):
    request = make_request(tmp_path)

    assert request.source_order == finder.DEFAULT_ORDER
    assert request.soulseek is None


def test_playlist_uses_its_dialog_folder_and_tags(monkeypatch, tmp_path):
    monkeypatch.setattr(music_job.time, "strftime", lambda fmt: "2026")
    fetched = make_playlist(cover_url="https://img/p.jpg")
    _, tags = install_soulseek_job(monkeypatch, fetched, all_flac())
    user_cover = tmp_path / "mia.jpg"
    proposals = []

    def on_confirm_playlist(proposal):
        proposals.append(proposal)
        return PlaylistReply(proposal.choice, user_cover)

    def on_confirm(proposal):
        raise AssertionError("una playlist no pasa por el diálogo de álbum")

    paths = run_music_job(
        soulseek_request(tmp_path),
        no_progress,
        on_confirm=on_confirm,
        on_confirm_playlist=on_confirm_playlist,
    )

    assert len(proposals) == 1
    assert proposals[0].choice == ReleaseChoice("Various Artists", "Mi lista", "2026")
    assert proposals[0].cover is not None
    assert proposals[0].cover_preview is not None
    assert paths[0].parent.name == "Various Artists - 2026 - Mi lista [FLAC]"
    assert {call["output_path"].name: call["tags"].artist for call in tags} == {
        "01 - Ana - Uno.flac": "Ana",
        "02 - Beto - Dos.flac": "Beto",
        "03 - Cris - Tres.flac": "Cris",
    }
    assert {call["tags"].album_artist for call in tags} == {"Various Artists"}
    assert [call["cover"] for call in tags] == [user_cover] * 3
    assert [path.name for path in paths] == [
        "01 - Ana - Uno.flac",
        "02 - Beto - Dos.flac",
        "03 - Cris - Tres.flac",
    ]


def test_playlist_without_dialog_uses_the_proposal(monkeypatch, tmp_path):
    monkeypatch.setattr(music_job.time, "strftime", lambda fmt: "2026")
    _, tags = install_soulseek_job(
        monkeypatch, make_playlist(cover_url="https://img/p.jpg"), all_flac()
    )

    paths = run_music_job(soulseek_request(tmp_path), no_progress)

    assert paths[0].parent.name == "Various Artists - 2026 - Mi lista [FLAC]"
    assert all(call["cover"].name == "cover.jpg" for call in tags)


def test_playlist_reply_without_cover_tags_without_it(monkeypatch, tmp_path):
    _, tags = install_soulseek_job(
        monkeypatch, make_playlist(cover_url="https://img/p.jpg"), all_flac()
    )

    run_music_job(
        soulseek_request(tmp_path),
        no_progress,
        on_confirm_playlist=lambda proposal: PlaylistReply(proposal.choice, None),
    )

    assert [call["cover"] for call in tags] == [None] * 3


def test_playlist_reply_none_cancels_and_leaves_no_folder(monkeypatch, tmp_path):
    clients, _ = install_soulseek_job(monkeypatch, make_playlist(), all_flac())
    request = soulseek_request(tmp_path)

    with pytest.raises(JobError) as excinfo:
        run_music_job(request, no_progress, on_confirm_playlist=lambda proposal: None)

    assert str(excinfo.value) == "cancelado"
    assert list(request.output_dir.iterdir()) == []
    assert clients[0].closed == 1


def test_playlist_warns_when_spotify_gives_fewer_tracks(monkeypatch, tmp_path):
    install_soulseek_job(monkeypatch, make_playlist(declared_total=5), all_flac())
    warnings = []

    run_music_job(soulseek_request(tmp_path), no_progress, on_warning=warnings.append)

    assert warnings[0] == (
        "Spotify solo dio 3 de 5 pistas de la playlist; las demás pueden ser "
        "episodios o pistas no disponibles."
    )


def test_playlist_with_all_tracks_does_not_warn(monkeypatch, tmp_path):
    install_soulseek_job(monkeypatch, make_playlist(), all_flac())
    warnings = []

    run_music_job(soulseek_request(tmp_path), no_progress, on_warning=warnings.append)

    assert warnings == []


def test_playlist_proposal_carries_declared_total(monkeypatch, tmp_path):
    install_soulseek_job(monkeypatch, make_playlist(declared_total=7), all_flac())
    totals = []

    def on_confirm_playlist(proposal):
        totals.append(proposal.declared_total)
        return PlaylistReply(proposal.choice, proposal.cover)

    run_music_job(
        soulseek_request(tmp_path), no_progress, on_confirm_playlist=on_confirm_playlist
    )

    assert totals == [7]


def test_playlist_reports_track_messages_and_announces(monkeypatch, tmp_path):
    install_soulseek_job(
        monkeypatch, make_playlist(), {index: sure(index) for index in (1, 2, 3)}
    )
    notices = []
    progress = []

    run_music_job(
        soulseek_request(tmp_path),
        progress.append,
        on_notice=notices.append,
    )

    assert "Playlist «Mi lista», 3 pistas." in notices
    assert "Pista 2/3" in {item.message for item in progress}


def test_album_all_flac_renames_folder_and_returns_new_paths(monkeypatch, tmp_path):
    install_soulseek_job(monkeypatch, make_album(), all_flac())
    request = soulseek_request(tmp_path)

    paths = run_music_job(request, no_progress)

    folder = request.output_dir / "Artista - 2000 - Disco [FLAC]"
    assert [path.parent for path in paths] == [folder] * 3
    assert all(path.is_file() and path.suffix == ".flac" for path in paths)
    assert not (request.output_dir / "Artista - 2000 - Disco").exists()


def test_done_track_rows_carry_the_final_path_and_the_others_do_not(
    monkeypatch, tmp_path
):
    install_soulseek_job(monkeypatch, make_album(), all_flac())
    updates = []

    paths = run_music_job(
        soulseek_request(tmp_path), no_progress, on_track=updates.append
    )

    assert all(u.path == "" for u in updates if u.phase != jobevents.PHASE_DONE)
    final = {update.index: update for update in updates}
    assert {update.phase for update in final.values()} == {jobevents.PHASE_DONE}
    assert [Path(final[index].path) for index in sorted(final)] == paths
    assert all(Path(final[index].path).is_absolute() for index in final)


def test_renaming_to_flac_reemits_ready_tracks_with_the_new_path(
    monkeypatch, tmp_path
):
    install_soulseek_job(monkeypatch, make_album(), all_flac())
    updates = []

    paths = run_music_job(
        soulseek_request(tmp_path), no_progress, on_track=updates.append
    )

    done = [update for update in updates if update.phase == jobevents.PHASE_DONE]
    old = [update for update in done if update.path not in {str(p) for p in paths}]
    assert old
    final = {update.index: update for update in updates}
    assert all(
        Path(final[index].path).parent.name == "Artista - 2000 - Disco [FLAC]"
        for index in final
    )
    assert all(
        (update.ext, update.fraction, update.source, update.error)
        == (final[update.index].ext, final[update.index].fraction,
            final[update.index].source, final[update.index].error)
        for update in old
    )


def test_one_mp3_from_soulseek_keeps_plain_folder(monkeypatch, tmp_path):
    resolutions = all_flac()
    resolutions[2] = slsk_sure(2, "m", ext=".mp3")
    install_soulseek_job(monkeypatch, make_album(), resolutions)

    paths = run_music_job(soulseek_request(tmp_path), no_progress)

    assert paths[0].parent.name == "Artista - 2000 - Disco"
    assert [path.suffix for path in paths] == [".flac", ".mp3", ".flac"]


def test_one_youtube_track_keeps_plain_folder(monkeypatch, tmp_path):
    resolutions = all_flac()
    resolutions[3] = sure(3)
    install_soulseek_job(monkeypatch, make_album(), resolutions)

    paths = run_music_job(soulseek_request(tmp_path), no_progress)

    assert paths[0].parent.name == "Artista - 2000 - Disco"
    assert paths[2].suffix == ".mp3"


def test_song_in_flac_does_not_rename_the_output_folder(monkeypatch, tmp_path):
    install_soulseek_job(monkeypatch, make_song(), {1: slsk_sure(1)})
    request = soulseek_request(tmp_path)

    paths = run_music_job(request, no_progress)

    assert paths == [request.output_dir / "Artista - Título.flac"]


def test_existing_flac_folder_keeps_name_and_warns(monkeypatch, tmp_path):
    install_soulseek_job(monkeypatch, make_album(), all_flac())
    request = soulseek_request(tmp_path)
    (request.output_dir / "Artista - 2000 - Disco [FLAC]").mkdir(parents=True)
    warnings = []

    paths = run_music_job(request, no_progress, on_warning=warnings.append)

    assert paths[0].parent.name == "Artista - 2000 - Disco"
    assert paths[0].is_file()
    assert any("Artista - 2000 - Disco [FLAC]" in text for text in warnings)


def test_failed_rename_keeps_name_and_warns(monkeypatch, tmp_path):
    install_soulseek_job(monkeypatch, make_album(), all_flac())
    warnings = []

    def broken_rename(self, target):
        raise OSError("en uso")

    monkeypatch.setattr(music_job.Path, "rename", broken_rename)

    paths = run_music_job(
        soulseek_request(tmp_path), no_progress, on_warning=warnings.append
    )

    assert paths[0].parent.name == "Artista - 2000 - Disco"
    assert any("en uso" in text for text in warnings)


def test_soulseek_without_account_is_skipped_with_a_warning(monkeypatch, tmp_path):
    fetched = make_album()
    calls = install_resolve(monkeypatch, {index: sure(index) for index in (1, 2, 3)})
    install_fetch(monkeypatch, fetched, service="spotify")
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    clients = install_slsk_client(monkeypatch)
    warnings = []
    notices = []

    paths = run_music_job(
        soulseek_request(tmp_path, soulseek=None),
        no_progress,
        on_warning=warnings.append,
        on_notice=notices.append,
    )

    assert "Soulseek está activado sin cuenta; se salta." in warnings
    assert clients == []
    assert {call["source"] for call in calls} == {SOURCE_YOUTUBE}
    assert "Buscando las pistas en YouTube…" in notices
    assert len(paths) == 3


@pytest.mark.parametrize(
    "settings",
    [
        None,
        SoulseekSettings(user="", password="clave"),
        SoulseekSettings(user="yo", password=""),
        SoulseekSettings(user="  ", password="clave"),
    ],
)
def test_soulseek_as_only_source_without_account_fails(monkeypatch, tmp_path, settings):
    install_fetch(monkeypatch, make_album(), service="spotify")
    clients = install_slsk_client(monkeypatch)

    with pytest.raises(JobError) as excinfo:
        run_music_job(
            soulseek_request(
                tmp_path, source_order=(SOURCE_SOULSEEK,), soulseek=settings
            ),
            no_progress,
        )

    assert str(excinfo.value) == (
        "Soulseek es la única fuente activa y no tiene cuenta: "
        "escríbela en la pestaña Spotify."
    )
    assert clients == []


def test_bandcamp_album_with_stream_ignores_soulseek_settings(monkeypatch, tmp_path):
    tracks = (
        make_track("Uno", number=1, stream_url="https://bc/1.mp3"),
        make_track("Dos", number=2, stream_url="https://bc/2.mp3"),
    )
    install_fetch(monkeypatch, make_album(tracks=tracks))
    install_web(monkeypatch)
    install_tag_mp3(monkeypatch)
    clients = install_slsk_client(monkeypatch)
    warnings = []

    paths = run_music_job(
        make_request(tmp_path, source_order=(SOURCE_SOULSEEK,)),
        no_progress,
        on_warning=warnings.append,
    )

    assert clients == []
    assert warnings == []
    assert paths[0].parent.name == "Artista - 2000 - Disco"
    assert [path.suffix for path in paths] == [".mp3", ".mp3"]


def test_notice_names_active_sources_in_order(monkeypatch, tmp_path):
    fetched = make_album()
    calls = install_resolve(monkeypatch, {index: sure(index) for index in (1, 2, 3)})
    install_fetch(monkeypatch, fetched, service="spotify")
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_slsk_client(monkeypatch)
    notices = []
    order = (SOURCE_SOULSEEK, SOURCE_BANDCAMP, SOURCE_YOUTUBE)

    run_music_job(
        soulseek_request(tmp_path, source_order=order),
        no_progress,
        on_notice=notices.append,
    )

    assert "Buscando las pistas en Soulseek, Bandcamp y YouTube…" in notices
    assert {call["source"] for call in calls} == set(order)


def test_client_is_closed_when_the_job_fails(monkeypatch, tmp_path):
    clients, _ = install_soulseek_job(monkeypatch, make_album(), all_flac())
    install_resolve(monkeypatch, {}, error=JobError("cancelado"))

    with pytest.raises(JobError):
        run_music_job(soulseek_request(tmp_path), no_progress)

    assert len(clients) == 1
    assert clients[0].closed == 1
    assert clients[0].settings == SETTINGS


def test_client_is_closed_when_the_job_ends_well(monkeypatch, tmp_path):
    clients, _ = install_soulseek_job(monkeypatch, make_album(), all_flac())

    run_music_job(soulseek_request(tmp_path), no_progress)

    assert clients[0].closed == 1


def test_client_is_not_created_without_soulseek_in_order(monkeypatch, tmp_path):
    clients, _ = install_soulseek_job(
        monkeypatch, make_album(), {index: sure(index) for index in (1, 2, 3)}
    )

    run_music_job(
        soulseek_request(tmp_path, source_order=finder.DEFAULT_ORDER), no_progress
    )

    assert clients == []


def review_choosing(candidate):
    """`on_review` que elige `candidate` para todas las pendientes."""

    def on_review(items):
        return [ReviewDecision(item.index, candidate) for item in items]

    return on_review


def test_review_choosing_soulseek_downloads_and_tags_with_its_extension(
    monkeypatch, tmp_path
):
    clients, tags = install_soulseek_job(
        monkeypatch, make_album(), {1: sure(1), 2: missing(2), 3: sure(3)}
    )

    paths = run_music_job(
        soulseek_request(tmp_path),
        no_progress,
        on_review=review_choosing(slsk_candidate("r", ext=".flac")),
    )

    assert clients[0].started[0]["path"] == "r"
    assert clients[0].started[0]["size"] == 1000
    assert [path.suffix for path in paths] == [".mp3", ".flac", ".mp3"]
    assert paths[1].name == "02 - Artista - Dos.flac"
    assert tags[0]["output_path"] == paths[1]
    assert tags[0]["input_path"] == clients[0].started[0]["local"]


def test_review_soulseek_failure_warns_and_counts_as_missing(monkeypatch, tmp_path):
    install_soulseek_job(
        monkeypatch,
        make_album(),
        {1: sure(1), 2: missing(2), 3: sure(3)},
        errors={"r": [SoulseekError("rejected", "rechazada")]},
    )
    warnings = []

    paths = run_music_job(
        soulseek_request(tmp_path),
        no_progress,
        on_review=review_choosing(slsk_candidate("r")),
        on_warning=warnings.append,
    )

    assert len(paths) == 2
    assert "Pista 2/3 «Dos» no se pudo bajar: rechazada" in warnings


def test_review_soulseek_cancelled_gives_job_error(monkeypatch, tmp_path):
    install_soulseek_job(
        monkeypatch,
        make_album(),
        {1: sure(1), 2: missing(2), 3: sure(3)},
        errors={"r": [SoulseekError("cancelled", "cancelada")]},
    )

    with pytest.raises(JobError) as excinfo:
        run_music_job(
            soulseek_request(tmp_path),
            no_progress,
            on_review=review_choosing(slsk_candidate("r")),
        )

    assert str(excinfo.value) == "cancelado"


def test_review_soulseek_download_stops_on_cancel(monkeypatch, tmp_path):
    clients, _ = install_soulseek_job(
        monkeypatch,
        make_album(),
        {1: sure(1), 2: missing(2), 3: sure(3)},
        stuck=("r",),
    )
    cancel = threading.Event()

    # La cancelación llega ya con la descarga lanzada.
    real_start = FakeSlskClient.start_download

    def start_then_cancel(self, *args):
        transfer = real_start(self, *args)
        cancel.set()
        return transfer

    monkeypatch.setattr(FakeSlskClient, "start_download", start_then_cancel)

    with pytest.raises(JobError) as excinfo:
        run_music_job(
            soulseek_request(tmp_path),
            no_progress,
            on_review=review_choosing(slsk_candidate("r")),
            cancel=cancel,
        )

    assert str(excinfo.value) == "cancelado"
    assert clients[0].transfers[0].cancelled is True


# --- filas de pistas y fuentes (jobevents) -----------------------------------


class ScriptedTransfer:
    """Descarga que recorre `states`, uno por sondeo, y al acabarlos termina.

    Con `hold` se queda en el último estado sin terminar nunca.
    """

    def __init__(self, local, states, *, hold=False, error=None):
        self._local = local
        self._states = states
        self._hold = hold
        self._error = error
        self._polls = 0

    def finished(self):
        self._polls += 1
        return not self._hold and self._polls > len(self._states)

    def state(self):
        position = min(self._polls, len(self._states)) - 1
        return self._states[max(position, 0)]

    def cancel(self):
        self._hold = True

    def result(self):
        if self._error is not None:
            raise self._error
        self._local.write_bytes(b"audio")
        return self._local


class ScriptedSlskClient:
    """Cliente de Soulseek; `plans` da, por `remote_path`, cómo se comporta."""

    def __init__(self, plans):
        self._plans = plans

    def start_download(self, user, path, local, size):
        return ScriptedTransfer(local, **self._plans[path])

    def close(self):
        pass





def slsk_state(phase, bytes=0, total=1000, speed=0, place=-1):
    """Estado de una descarga de Soulseek."""
    return TransferState(phase, bytes, total, speed, place, "")


def install_events_resolve(monkeypatch, resolutions, *, seen_at_search=None):
    """Sustituye la búsqueda; `seen_at_search()` corre al empezar a buscar."""

    class FakeSourceSearch:
        def __init__(self, fetched, choice, *, sources=None, on_warning=None, cancel=None):
            pass

        def search(self, source, indexes, on_track=None):
            if seen_at_search is not None:
                seen_at_search()
            found = {}
            for index in indexes:
                matches = []
                resolution = resolutions.get(index)
                if resolution is not None:
                    matches = [
                        match
                        for match in resolution.matches
                        if match.candidate.source == source
                    ]
                if matches:
                    found[index] = matches
                if on_track is not None:
                    on_track(index, matches)
            return found

    monkeypatch.setattr(music_job.finder, "SourceSearch", FakeSourceSearch)


def install_events_job(monkeypatch, fetched, resolutions, plans=None, seen_at_search=None):
    """Dobles de un trabajo completo, con el lote de Soulseek sobre un reloj falso."""
    install_soulseek_job(monkeypatch, fetched, resolutions)
    install_fetch(monkeypatch, fetched)
    install_events_resolve(monkeypatch, resolutions, seen_at_search=seen_at_search)
    monkeypatch.setattr(
        music_job.soulseek,
        "SoulseekClient",
        lambda settings: ScriptedSlskClient(plans or {}),
    )
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(music_job.time, "sleep", sleep)
    monkeypatch.setattr(music_job.slsk_batch.time, "monotonic", lambda: now[0])


def rows_of(updates, index):
    """Filas emitidas para una pista."""
    return [update for update in updates if update.index == index]


def phases_of(updates, index):
    """Fases por las que pasó una pista, en orden y sin repetir seguidas."""
    phases = []
    for update in rows_of(updates, index):
        if not phases or phases[-1] != update.phase:
            phases.append(update.phase)
    return phases


def test_three_pending_before_the_search_and_every_track_ends_done(monkeypatch, tmp_path):
    updates = []
    at_search = []
    resolutions = {
        1: sure(1),
        2: sure(2, source=SOURCE_BANDCAMP, stream_url="https://bc/2"),
        3: slsk_sure(3),
    }
    install_events_job(
        monkeypatch,
        make_album(),
        resolutions,
        {"s3": {"states": []}},
        seen_at_search=lambda: at_search.extend(updates),
    )

    run_music_job(
        soulseek_request(
            tmp_path,
            source_order=(SOURCE_SOULSEEK, SOURCE_BANDCAMP, SOURCE_YOUTUBE),
        ),
        no_progress,
        on_track=updates.append,
    )

    first_rows = [rows_of(updates, index)[0] for index in range(3)]
    assert [(u.index, u.number, u.title, u.phase) for u in first_rows] == [
        (0, 1, "Uno", jobevents.PHASE_PENDING),
        (1, 2, "Dos", jobevents.PHASE_PENDING),
        (2, 3, "Tres", jobevents.PHASE_PENDING),
    ]
    finals = [rows_of(updates, index)[-1] for index in range(3)]
    assert [update.phase for update in finals] == [jobevents.PHASE_DONE] * 3
    assert [(u.source, u.ext) for u in finals] == [
        (SOURCE_YOUTUBE, ".mp3"),
        (SOURCE_BANDCAMP, ".mp3"),
        (SOURCE_SOULSEEK, ".flac"),
    ]


def test_web_candidate_row_carries_its_page(monkeypatch, tmp_path):
    updates = []
    install_events_job(monkeypatch, make_song(), {1: sure(1, url="https://yt/1")})

    run_music_job(make_request(tmp_path), no_progress, on_track=updates.append)

    assert updates[-1].source == SOURCE_YOUTUBE
    assert updates[-1].url == "https://yt/1"


def test_soulseek_row_has_no_page(monkeypatch, tmp_path):
    updates = []
    install_events_job(
        monkeypatch, make_song(), {1: slsk_sure(1)}, {"s1": {"states": []}}
    )

    run_music_job(soulseek_request(tmp_path), no_progress, on_track=updates.append)

    assert updates[-1].source == SOURCE_SOULSEEK
    assert updates[-1].url == ""


def test_review_row_without_chosen_candidate_has_no_page(monkeypatch, tmp_path):
    updates = []
    install_events_job(monkeypatch, make_song(), {1: doubt(1)})

    with pytest.raises(JobError):
        run_music_job(make_request(tmp_path), no_progress, on_track=updates.append)

    matched = [u for u in updates if u.phase == jobevents.PHASE_REVIEW]
    assert matched[-1].source == SOURCE_YOUTUBE
    assert matched[-1].url == ""


def test_stream_source_goes_through_download_convert_tag_and_done(monkeypatch, tmp_path):
    updates = []
    install_events_job(monkeypatch, make_song(), {1: sure(1)})

    run_music_job(make_request(tmp_path), no_progress, on_track=updates.append)

    assert phases_of(updates, 0)[-4:] == [
        jobevents.PHASE_DOWNLOADING,
        jobevents.PHASE_CONVERTING,
        jobevents.PHASE_TAGGING,
        jobevents.PHASE_DONE,
    ]
    assert updates[-1].bitrate == 160
    downloading = [
        u for u in updates if u.phase == jobevents.PHASE_DOWNLOADING and u.fraction
    ]
    assert downloading[0].fraction == 1.0


def test_own_stream_track_reports_bytes_speed_and_source(monkeypatch, tmp_path):
    updates = []
    tracks = (make_track("Uno", stream_url="https://bc/1"),)
    install_events_job(monkeypatch, make_album(tracks=tracks), {})
    install_web(monkeypatch, progress=[(500, 1000)])
    ticks = count()
    monkeypatch.setattr(music_job.time, "monotonic", lambda: float(next(ticks)))

    run_music_job(make_request(tmp_path), no_progress, on_track=updates.append)

    assert phases_of(updates, 0) == [
        jobevents.PHASE_PENDING,
        jobevents.PHASE_DOWNLOADING,
        jobevents.PHASE_TAGGING,
        jobevents.PHASE_DONE,
    ]
    moving = [u for u in updates if u.bytes == 500]
    assert (moving[0].total, moving[0].fraction) == (1000, 0.5)
    assert moving[0].speed > 0
    assert updates[-1].source == SOURCE_BANDCAMP
    assert updates[-1].bitrate == 128


def test_real_finder_sends_sources_and_found_rows_to_the_job(monkeypatch, tmp_path):
    install_fetch(monkeypatch, make_song(title="Uno"), service="spotify")
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    candidate = Candidate(SOURCE_YOUTUBE, "https://yt/u", "Uno", "Artista", 180.0)
    sources = finder.Sources(
        search_albums=lambda query: [],
        album_tracks=lambda browse_id: [],
        search_songs=lambda query: [],
        search_youtube=lambda query: [candidate],
        search_soundcloud=lambda query: [],
        search_bandcamp=lambda query: [],
    )
    monkeypatch.setattr(music_job.finder, "default_sources", lambda *args: sources)
    updates = []
    source_updates = []

    run_music_job(
        make_request(
            tmp_path, url=SPOTIFY_PLAYLIST_URL, source_order=(SOURCE_YOUTUBE,)
        ),
        no_progress,
        on_track=updates.append,
        on_source=source_updates.append,
    )

    assert [(u.source, u.state, u.found) for u in source_updates] == [
        (SOURCE_YOUTUBE, jobevents.SOURCE_TRYING, 0),
        (SOURCE_YOUTUBE, jobevents.SOURCE_DONE, 1),
    ]
    assert phases_of(updates, 0)[:3] == [
        jobevents.PHASE_PENDING,
        jobevents.PHASE_SEARCHING,
        jobevents.PHASE_FOUND,
    ]


def test_batch_phases_carry_place_wait_bytes_and_speed(monkeypatch, tmp_path):
    states = [
        slsk_state("conectando"),
        slsk_state("en-cola", place=3),
        slsk_state("en-cola", place=3),
        slsk_state("en-cola", place=3),
        slsk_state("en-cola", place=3),
        slsk_state("en-cola", place=3),
        slsk_state("descargando", bytes=500, speed=70),
    ]
    updates = []
    install_events_job(
        monkeypatch, make_song(), {1: slsk_sure(1, "a")}, {"a": {"states": states}}
    )

    run_music_job(soulseek_request(tmp_path), no_progress, on_track=updates.append)

    assert jobevents.PHASE_CONNECTING in phases_of(updates, 0)
    queued = [u for u in updates if u.phase == jobevents.PHASE_QUEUED]
    assert queued[0].place == 3
    assert queued[0].wait_limit == 0.0
    assert queued[-1].waited == 1.0
    assert queued[-1].user == "par"
    moving = [u for u in updates if u.bytes == 500][0]
    assert moving.phase == jobevents.PHASE_DOWNLOADING
    assert (moving.total, moving.speed, moving.fraction) == (1000, 70.0, 0.5)
    assert (moving.place, moving.waited, moving.wait_limit) == (-1, 0.0, 0.0)


def test_stuck_candidate_keeps_the_row_alive_and_moves_to_the_next(monkeypatch, tmp_path):
    plans = {
        "a": {"states": [slsk_state("en-cola")], "hold": True},
        "b": {"states": [slsk_state("descargando", bytes=10)]},
    }
    updates = []
    install_events_job(monkeypatch, make_song(), {1: slsk_sure(1, "a", "b")}, plans)

    run_music_job(
        soulseek_request(
            tmp_path, soulseek=SoulseekSettings(user="yo", password="c", wait_seconds=1)
        ),
        no_progress,
        on_track=updates.append,
    )

    assert {u.attempts for u in updates if u.phase == jobevents.PHASE_QUEUED} == {2}
    assert [u for u in updates if u.bytes == 10][0].attempt == 2
    assert jobevents.PHASE_FAILED not in phases_of(updates, 0)
    assert updates[-1].phase == jobevents.PHASE_DONE


def test_exhausted_candidates_fail_with_their_error(monkeypatch, tmp_path):
    error = SoulseekError("rejected", "rechazada")
    plans = {
        "a": {"states": [slsk_state("en-cola")], "error": error},
        "b": {"states": [slsk_state("en-cola")], "error": error},
    }
    updates = []
    install_events_job(monkeypatch, make_song(), {1: slsk_sure(1, "a", "b")}, plans)

    with pytest.raises(JobError):
        run_music_job(soulseek_request(tmp_path), no_progress, on_track=updates.append)

    phases = [u.phase for u in updates]
    first_failed = phases.index(jobevents.PHASE_FAILED)
    assert any(u.attempt == 2 for u in updates[:first_failed])
    assert updates[first_failed].error == "rechazada"
    assert updates[-1].phase == jobevents.PHASE_FAILED
    assert updates[-1].error == "rechazada"


def test_failed_batch_with_other_source_waits_for_it_and_counts_attempts(
    monkeypatch, tmp_path
):
    resolution = slsk_sure(1, "a")
    matches = (*resolution.matches, make_match(SOURCE_YOUTUBE, "https://yt/x"))
    plans = {"a": {"states": [], "error": SoulseekError("rejected", "rechazada")}}
    updates = []
    install_events_job(
        monkeypatch,
        make_song(),
        {1: make_resolution(1, STATUS_SURE, matches)},
        plans,
    )

    run_music_job(soulseek_request(tmp_path), no_progress, on_track=updates.append)

    assert jobevents.PHASE_FAILED not in phases_of(updates, 0)
    fallback = [u for u in updates if u.source == SOURCE_YOUTUBE]
    assert max(u.attempt for u in fallback) == 2
    assert max(u.attempts for u in fallback) == 2
    assert updates[-1].phase == jobevents.PHASE_DONE


def test_identical_state_in_consecutive_polls_gives_one_update(monkeypatch, tmp_path):
    states = [slsk_state("descargando", bytes=500, speed=70)] * 10
    updates = []
    install_events_job(
        monkeypatch, make_song(), {1: slsk_sure(1, "a")}, {"a": {"states": states}}
    )

    run_music_job(soulseek_request(tmp_path), no_progress, on_track=updates.append)

    assert len([u for u in updates if u.bytes == 500]) == 1


def test_queue_wait_updates_once_per_second_not_once_per_poll(monkeypatch, tmp_path):
    polls_per_second = round(1 / music_job.slsk_batch.POLL_SECONDS)
    states = [slsk_state("en-cola", place=2)] * polls_per_second
    updates = []
    install_events_job(
        monkeypatch, make_song(), {1: slsk_sure(1, "a")}, {"a": {"states": states}}
    )

    run_music_job(soulseek_request(tmp_path), no_progress, on_track=updates.append)

    assert len([u for u in updates if u.phase == jobevents.PHASE_QUEUED]) == 1


def test_batch_progress_has_no_message_and_grows_with_finished_tracks(
    monkeypatch, tmp_path
):
    idle = slsk_state("en-cola")
    half = slsk_state("descargando", bytes=500, speed=70)
    plans = {
        "a": {"states": []},
        "b": {"states": [idle, idle, half, half]},
        "c": {"states": [idle] * 8},
    }
    resolutions = {1: slsk_sure(1, "a"), 2: slsk_sure(2, "b"), 3: slsk_sure(3, "c")}
    install_events_job(monkeypatch, make_album(), resolutions, plans)
    seen = []

    run_music_job(soulseek_request(tmp_path), seen.append)

    batch = [item for item in seen if item.stage == "download"]
    fractions = [item.fraction for item in batch]
    assert all("Soulseek:" not in item.message for item in seen)
    assert fractions == sorted(fractions)
    assert seen[-1].fraction == pytest.approx(1.0)
    assert {item.message for item in batch} <= {
        "Pista 1/3",
        "Pista 2/3",
        "Pista 3/3",
    }
    assert any(item.speed == 70 for item in batch)


def test_failed_tracks_do_not_count_as_finished_in_progress(monkeypatch, tmp_path):
    plans = {
        "a": {"states": [], "error": SoulseekError("rejected", "rechazada")},
        "b": {"states": [slsk_state("en-cola")]},
    }
    tracks = (make_track("Uno", number=1), make_track("Dos", number=2))
    resolutions = {1: slsk_sure(1, "a"), 2: slsk_sure(2, "b")}
    install_events_job(monkeypatch, make_album(tracks=tracks), resolutions, plans)
    seen = []

    run_music_job(soulseek_request(tmp_path), seen.append)

    batch = [item.fraction for item in seen if item.stage == "download"]
    assert batch[0] == pytest.approx(music_job.SEARCH_WEIGHT)


@pytest.mark.parametrize(
    ("phase", "expected"),
    [
        ("en-cola", jobevents.PHASE_QUEUED),
        ("conectando", jobevents.PHASE_CONNECTING),
        ("descargando", jobevents.PHASE_DOWNLOADING),
        ("reintentando", jobevents.PHASE_CONNECTING),
        ("completa", jobevents.PHASE_DOWNLOADING),
        ("transfiriendo", jobevents.PHASE_CONNECTING),
        ("", jobevents.PHASE_CONNECTING),
    ],
)
def test_bridge_phase_translation(monkeypatch, tmp_path, phase, expected):
    updates = []
    install_events_job(
        monkeypatch,
        make_song(),
        {1: slsk_sure(1, "a")},
        {"a": {"states": [slsk_state(phase, bytes=5)]}},
    )

    run_music_job(soulseek_request(tmp_path), no_progress, on_track=updates.append)

    assert expected in [u.phase for u in updates if u.user]


def test_unknown_total_of_the_bridge_is_zero_in_the_row(monkeypatch, tmp_path):
    updates = []
    states = [slsk_state("descargando", bytes=5, total=-1)]
    install_events_job(
        monkeypatch, make_song(), {1: slsk_sure(1, "a")}, {"a": {"states": states}}
    )

    run_music_job(soulseek_request(tmp_path), no_progress, on_track=updates.append)

    moving = [u for u in updates if u.bytes == 5][0]
    assert (moving.total, moving.fraction) == (0, 0.0)


def test_review_with_one_skipped_and_one_chosen(monkeypatch, tmp_path):
    tracks = (make_track("Uno", number=1), make_track("Dos", number=2))
    updates = []
    install_events_job(
        monkeypatch, make_album(tracks=tracks), {1: doubt(1), 2: missing(2)}
    )

    def on_review(items):
        return [
            ReviewDecision(1, None),
            ReviewDecision(2, manual_candidate()),
        ]

    run_music_job(
        make_request(tmp_path), no_progress, on_review=on_review, on_track=updates.append
    )

    assert rows_of(updates, 0)[-1].phase == jobevents.PHASE_SKIPPED
    assert rows_of(updates, 1)[-1].phase == jobevents.PHASE_DONE
    reviewing = [u for u in updates if u.phase == jobevents.PHASE_REVIEW]
    assert [(u.index, u.error) for u in reviewing] == [
        (0, "solo hay candidatos dudosos"),
        (1, "no se encontró en ninguna fuente"),
    ]
    assert reviewing[0].source == SOURCE_YOUTUBE


def test_review_row_is_already_shown_when_the_dialog_opens(monkeypatch, tmp_path):
    updates = []
    install_events_job(monkeypatch, make_song(), {1: doubt(1)})
    at_review = []

    def on_review(items):
        at_review.append(updates[-1].phase)
        return [ReviewDecision(1, None)]

    with pytest.raises(JobError):
        run_music_job(
            make_request(tmp_path),
            no_progress,
            on_review=on_review,
            on_track=updates.append,
        )

    assert at_review == [jobevents.PHASE_REVIEW]


def test_closed_review_skips_every_pending_track(monkeypatch, tmp_path):
    updates = []
    install_events_job(monkeypatch, make_song(), {1: doubt(1)})

    with pytest.raises(JobError):
        run_music_job(
            make_request(tmp_path),
            no_progress,
            on_review=lambda items: None,
            on_track=updates.append,
        )

    assert updates[-1].phase == jobevents.PHASE_SKIPPED


def test_without_review_doubts_are_skipped_and_failures_stay_failed(monkeypatch, tmp_path):
    tracks = (make_track("Uno", number=1), make_track("Dos", number=2))
    resolutions = {1: doubt(1), 2: sure(2, url="https://malo/2")}
    updates = []
    install_events_job(monkeypatch, make_album(tracks=tracks), resolutions)
    install_download(
        monkeypatch, fail_urls={"https://malo/2": DownloadError("sin vídeo")}
    )

    with pytest.raises(JobError):
        run_music_job(make_request(tmp_path), no_progress, on_track=updates.append)

    assert rows_of(updates, 0)[-1].phase == jobevents.PHASE_SKIPPED
    last = rows_of(updates, 1)[-1]
    assert (last.phase, last.error) == (jobevents.PHASE_FAILED, "sin vídeo")


def test_failure_goes_to_review_with_its_detail_and_then_to_its_final_phase(
    monkeypatch, tmp_path
):
    updates = []
    install_events_job(monkeypatch, make_song(), {1: sure(1, url="https://malo/1")})
    install_download(
        monkeypatch, fail_urls={"https://malo/1": DownloadError("sin vídeo")}
    )

    def on_review(items):
        return [ReviewDecision(1, manual_candidate())]

    run_music_job(
        make_request(tmp_path), no_progress, on_review=on_review, on_track=updates.append
    )

    assert phases_of(updates, 0)[-5:] == [
        jobevents.PHASE_REVIEW,
        jobevents.PHASE_DOWNLOADING,
        jobevents.PHASE_CONVERTING,
        jobevents.PHASE_TAGGING,
        jobevents.PHASE_DONE,
    ]
    assert [u.error for u in updates if u.phase == jobevents.PHASE_REVIEW] == ["sin vídeo"]


def test_failed_choice_in_review_ends_failed(monkeypatch, tmp_path):
    updates = []
    install_events_job(monkeypatch, make_song(), {1: doubt(1)})
    bad = manual_candidate("https://malo/1")
    install_download(monkeypatch, fail_urls={bad.url: DownloadError("sin vídeo")})

    with pytest.raises(JobError):
        run_music_job(
            make_request(tmp_path),
            no_progress,
            on_review=lambda items: [ReviewDecision(1, bad)],
            on_track=updates.append,
        )

    assert (updates[-1].phase, updates[-1].error) == (
        jobevents.PHASE_FAILED,
        "sin vídeo",
    )


def test_soulseek_outside_the_batch_reports_the_same_phases(monkeypatch, tmp_path):
    states = [slsk_state("en-cola", place=4), slsk_state("descargando", bytes=9, speed=3)]
    updates = []
    install_events_job(
        monkeypatch, make_song(), {1: doubt(1)}, {"r": {"states": states}}
    )
    monkeypatch.setattr(music_job.slsk_batch, "POLL_SECONDS", 0)

    run_music_job(
        soulseek_request(tmp_path),
        no_progress,
        on_review=lambda items: [ReviewDecision(1, slsk_candidate("r"))],
        on_track=updates.append,
    )

    queued = [u for u in updates if u.phase == jobevents.PHASE_QUEUED][0]
    assert (queued.place, queued.wait_limit, queued.user) == (4, 0.0, "par")
    assert [u for u in updates if u.bytes == 9][0].phase == jobevents.PHASE_DOWNLOADING
    assert (updates[-1].phase, updates[-1].ext) == (jobevents.PHASE_DONE, ".flac")


def test_callbacks_retire_the_notices_the_table_already_gives(monkeypatch, tmp_path):
    notices = []
    install_events_job(monkeypatch, make_song(), {1: sure(1)})

    run_music_job(
        make_request(tmp_path),
        no_progress,
        on_notice=notices.append,
        on_track=lambda update: None,
        on_source=lambda update: None,
    )

    assert not any("←" in text for text in notices)
    assert not any(text.startswith("Buscando las pistas") for text in notices)
    assert any(text.startswith("Encontradas") for text in notices)


def test_without_callbacks_the_notices_stay(monkeypatch, tmp_path):
    notices = []
    install_events_job(monkeypatch, make_song(), {1: sure(1)})

    run_music_job(make_request(tmp_path), no_progress, on_notice=notices.append)

    assert any("←" in text for text in notices)
    assert any(text.startswith("Buscando las pistas") for text in notices)


# --- decisión ante la cola de Soulseek ----------------------------------------


# --- cola de Soulseek con los carriles ---------------------------------------


class QueueTransfer:
    """Descarga de cola que termina tras `polls` sondeos, o nunca con None."""

    def __init__(self, local, polls=None):
        self._local = Path(local)
        self._polls = 0
        self._polls_limit = polls
        self.cancelled = False

    def finished(self):
        self._polls += 1
        return self._polls_limit is not None and self._polls > self._polls_limit

    def state(self):
        return TransferState("en-cola", 0, 1000, 0, -1, "")

    def cancel(self):
        self.cancelled = True

    def result(self):
        self._local.write_bytes(b"audio")
        return self._local


class QueueClient:
    """Cliente de Soulseek con descargas de cola."""

    def __init__(self, polls=None):
        self._polls = polls
        self.transfers = {}
        self.closed = 0

    def start_download(self, user, path, local, size):
        transfer = QueueTransfer(local, self._polls)
        self.transfers[path] = transfer
        return transfer

    def close(self):
        self.closed += 1


def queue_resolution(index, name):
    """Pista con candidato de Soulseek y alternativa segura de YouTube."""
    return make_resolution(
        index,
        STATUS_SURE,
        [
            Match(slsk_candidate(name), LEVEL_SURE, 10.0, 0.0),
            make_match(SOURCE_YOUTUBE, f"https://yt/{index}"),
        ],
    )


def install_queue_client(monkeypatch, polls=None):
    """Soulseek con descargas que no se quedan colgadas y esperas sin dormir."""
    client = QueueClient(polls)
    monkeypatch.setattr(music_job.soulseek, "SoulseekClient", lambda settings: client)
    monkeypatch.setattr(music_job, "SOULSEEK_QUEUE_GRACE_SECONDS", 0)
    monkeypatch.setattr(music_job.slsk_batch, "POLL_SECONDS", 0)
    return client


def test_queue_asks_once_per_job_and_waits(monkeypatch, tmp_path):
    tracks = (make_track("Uno", number=1), make_track("Dos", number=2))
    install_soulseek_job(
        monkeypatch,
        make_album(tracks=tracks),
        {1: queue_resolution(1, "a"), 2: queue_resolution(2, "b")},
    )
    client = install_queue_client(monkeypatch, polls=3)
    asks = []

    def on_queue_choice(items):
        asks.append(items)
        return QUEUE_WAIT

    paths = run_music_job(
        soulseek_request(tmp_path), no_progress, on_queue_choice=on_queue_choice
    )

    assert len(asks) == 1
    assert [path.suffix for path in paths] == [".flac", ".flac"]
    assert client.transfers["a"].cancelled is False
    assert client.transfers["b"].cancelled is False


def test_queue_use_alternative_retires_the_download_and_uses_the_other_lane(
    monkeypatch, tmp_path,
):
    install_soulseek_job(
        monkeypatch, make_song(), {1: queue_resolution(1, "a")}
    )
    client = install_queue_client(monkeypatch)
    asks = []

    def on_queue_choice(items):
        asks.append(items)
        return QUEUE_USE_ALTERNATIVE

    paths = run_music_job(
        soulseek_request(tmp_path), no_progress, on_queue_choice=on_queue_choice
    )

    assert len(asks) == 1
    assert client.transfers["a"].cancelled is True
    assert [path.suffix for path in paths] == [".mp3"]


def test_queue_without_callback_waits_without_asking(monkeypatch, tmp_path):
    install_soulseek_job(
        monkeypatch, make_song(), {1: queue_resolution(1, "a")}
    )
    client = install_queue_client(monkeypatch, polls=2)

    paths = run_music_job(soulseek_request(tmp_path), no_progress)

    assert [path.suffix for path in paths] == [".flac"]
    assert client.transfers["a"].cancelled is False


def test_queue_without_alternative_does_not_ask(monkeypatch, tmp_path):
    install_soulseek_job(monkeypatch, make_song(), {1: slsk_sure(1, "a")})
    install_queue_client(monkeypatch, polls=2)
    asks = []
    notices = []

    paths = run_music_job(
        soulseek_request(tmp_path),
        no_progress,
        on_queue_choice=lambda items: asks.append(items) or QUEUE_WAIT,
        on_notice=notices.append,
    )

    assert asks == []
    assert [path.suffix for path in paths] == [".flac"]
    assert any("sin alternativa" in text for text in notices)


def test_cancel_during_the_queue_question_cancels_the_transfer(monkeypatch, tmp_path):
    install_soulseek_job(
        monkeypatch, make_song(), {1: queue_resolution(1, "a")}
    )
    client = install_queue_client(monkeypatch)
    cancel = threading.Event()

    def answer(items):
        cancel.set()
        return QUEUE_WAIT

    with pytest.raises(JobError, match="cancelado"):
        run_music_job(
            soulseek_request(tmp_path),
            no_progress,
            on_queue_choice=answer,
            cancel=cancel,
        )

    assert client.transfers["a"].cancelled is True


# --- reintento de pistas -----------------------------------------------------


def make_retry(tmp_path, fetched, tracks, *, source_order=(SOURCE_YOUTUBE,), soulseek=None):
    destination = tmp_path / "destino" / "Artista - 2000 - Disco"
    destination.mkdir(parents=True, exist_ok=True)
    return music_job.MusicRetry(
        release=fetched,
        choice=ReleaseChoice("Artista", "Disco", "2000"),
        destination=destination,
        output_dir=tmp_path / "destino",
        cookie_source=FILE_COOKIES,
        source_order=source_order,
        soulseek=soulseek,
        tracks=tuple(tracks),
    )


def test_retry_keeps_the_original_tags_and_folder(monkeypatch, tmp_path):
    fetched = make_album()
    install_download(monkeypatch)
    convert_calls = install_convert_to_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {2: sure(2)})
    retry = make_retry(
        tmp_path, fetched, [music_job.RetryTrack(2, music_job.RETRY_ALL)]
    )

    paths = music_job.run_music_retry(retry, lambda p: None)

    assert paths[0].name.startswith("02 - Artista - Dos")
    assert paths[0].parent == retry.destination
    tags = convert_calls[0]["tags"]
    assert (tags.track, tags.album, tags.artist) == (2, "Disco", "Artista")


def test_retry_link_downloads_the_pasted_candidate(monkeypatch, tmp_path):
    fetched = make_album()
    downloads = install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    candidate = Candidate(SOURCE_MANUAL, "https://pegado/uno", "", "", 0.0)
    retry = make_retry(
        tmp_path,
        fetched,
        [music_job.RetryTrack(1, music_job.RETRY_LINK, candidate)],
    )

    paths = music_job.run_music_retry(retry, lambda p: None)

    assert [call["url"] for call in downloads] == ["https://pegado/uno"]
    assert paths[0].name.startswith("01 - ")


def test_retry_soulseek_without_account_gives_the_exact_error(tmp_path):
    retry = make_retry(
        tmp_path,
        make_album(),
        [music_job.RetryTrack(1, music_job.RETRY_SOULSEEK)],
        soulseek=None,
    )

    with pytest.raises(JobError) as excinfo:
        music_job.run_music_retry(retry, lambda p: None)

    assert str(excinfo.value) == (
        "Configura la cuenta de Soulseek en la pestaña Spotify"
    )


def test_retry_all_on_soundcloud_track_searches_instead_of_reusing_source_url(
    monkeypatch, tmp_path
):
    failed_url = "https://soundcloud.com/a/fallida"
    tracks = (
        make_track(
            "Uno",
            number=1,
            source_url=failed_url,
            source=SOURCE_SOUNDCLOUD,
        ),
    )
    fetched = make_album(tracks=tracks)
    downloads = install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    searches = install_resolve(monkeypatch, {1: sure(1)})
    retry = make_retry(
        tmp_path,
        fetched,
        [music_job.RetryTrack(1, music_job.RETRY_ALL)],
        source_order=(SOURCE_YOUTUBE,),
    )

    paths = music_job.run_music_retry(retry, lambda p: None)

    assert searches and searches[0]["source"] == SOURCE_YOUTUBE
    assert [call["url"] for call in downloads] == ["https://yt/1"]
    assert failed_url not in {call["url"] for call in downloads}
    assert len(paths) == 1


def test_retry_recalculates_the_flac_mark_with_the_whole_folder(monkeypatch, tmp_path):
    fetched = make_album()
    install_slsk_client(monkeypatch)
    install_tag_audio(monkeypatch)
    install_resolve(monkeypatch, {1: slsk_sure(1, "a")})
    retry = make_retry(
        tmp_path,
        fetched,
        [music_job.RetryTrack(1, music_job.RETRY_ALL)],
        source_order=(SOURCE_SOULSEEK,),
        soulseek=SETTINGS,
    )
    (retry.destination / "02 - Artista - Dos.flac").write_bytes(b"flac")
    updates = []

    paths = music_job.run_music_retry(
        retry, lambda p: None, on_track=updates.append
    )

    assert paths[0].parent.name == "Artista - 2000 - Disco [FLAC]"
    final = {update.index: update for update in updates}
    assert Path(final[0].path).parent.name == "Artista - 2000 - Disco [FLAC]"
    assert Path(final[0].path).name == paths[0].name


def test_retry_with_an_mp3_in_the_folder_keeps_the_plain_name(monkeypatch, tmp_path):
    fetched = make_album()
    install_slsk_client(monkeypatch)
    install_tag_audio(monkeypatch)
    install_resolve(monkeypatch, {1: slsk_sure(1, "a")})
    retry = make_retry(
        tmp_path,
        fetched,
        [music_job.RetryTrack(1, music_job.RETRY_ALL)],
        source_order=(SOURCE_SOULSEEK,),
        soulseek=SETTINGS,
    )
    (retry.destination / "02 - Artista - Dos.mp3").write_bytes(b"mp3")

    paths = music_job.run_music_retry(retry, lambda p: None)

    assert paths[0].parent.name == "Artista - 2000 - Disco"


def test_transient_failure_is_retried_before_the_review(monkeypatch, tmp_path):
    tracks = (make_track("Uno", number=1), make_track("Dos", number=2))
    fetched = make_album(tracks=tracks)
    install_fetch(monkeypatch, fetched)
    install_soulseek_job(monkeypatch, fetched, {1: sure(1), 2: doubt(2)})
    install_download(monkeypatch)
    real = music_job.downloader.download
    failed = []

    def flaky(url, **kwargs):
        if not failed:
            failed.append(url)
            raise DownloadError("HTTP Error 403: Forbidden")
        return real(url, **kwargs)

    monkeypatch.setattr(music_job.downloader, "download", flaky)
    offered = []

    def on_review(items):
        offered.extend(item.index for item in items)
        return []

    paths = run_music_job(
        make_request(tmp_path), no_progress, on_review=on_review
    )

    assert failed == ["https://yt/1"]
    assert offered == [2]
    assert len(paths) == 1


class BytesTransfer:
    """Descarga que ya recibe bytes y termina tras dos sondeos."""

    def __init__(self, local):
        self._local = Path(local)
        self._polls = 0
        self.cancelled = False

    def finished(self):
        self._polls += 1
        return self._polls > 2

    def state(self):
        return TransferState("en-cola", 10, 1000, 0, -1, "")

    def cancel(self):
        self.cancelled = True

    def result(self):
        self._local.write_bytes(b"audio")
        return self._local


class BytesClient:
    def __init__(self):
        self.transfers = {}

    def start_download(self, user, path, local, size):
        transfer = BytesTransfer(local)
        self.transfers[path] = transfer
        return transfer

    def close(self):
        pass


def test_bytes_received_never_count_as_queued(monkeypatch, tmp_path):
    install_soulseek_job(
        monkeypatch, make_song(), {1: queue_resolution(1, "a")}
    )
    client = BytesClient()
    monkeypatch.setattr(music_job.soulseek, "SoulseekClient", lambda settings: client)
    monkeypatch.setattr(music_job, "SOULSEEK_QUEUE_GRACE_SECONDS", 0)
    monkeypatch.setattr(music_job.slsk_batch, "POLL_SECONDS", 0)
    asks = []

    paths = run_music_job(
        soulseek_request(tmp_path),
        no_progress,
        on_queue_choice=lambda items: asks.append(items) or QUEUE_WAIT,
    )

    assert asks == []
    assert client.transfers["a"].cancelled is False
    assert [path.suffix for path in paths] == [".flac"]


class TimedTransfer:
    """Descarga que no da puesto ni bytes y termina (o se cancela) tras `after` sondeos."""

    def __init__(self, local, *, place, after):
        self._local = Path(local)
        self._place = place
        self._after = after
        self._polls = 0
        self.cancelled = False

    def finished(self):
        self._polls += 1
        return self._polls > self._after

    def state(self):
        return TransferState("conectando", 0, 1000, 0, self._place, "")

    def cancel(self):
        self.cancelled = True

    def result(self):
        self._local.write_bytes(b"audio")
        return self._local


class TimedClient:
    """Cliente de Soulseek con descargas de `TimedTransfer`."""

    def __init__(self, *, place, after):
        self._place = place
        self._after = after
        self.transfers = {}

    def start_download(self, user, path, local, size):
        transfer = TimedTransfer(local, place=self._place, after=self._after)
        self.transfers[path] = transfer
        return transfer

    def close(self):
        pass


def install_timed_soulseek(monkeypatch, *, place, after=8):
    """Soulseek que tarda más que la base sin dar puesto ni bytes."""
    client = TimedClient(place=place, after=after)
    monkeypatch.setattr(music_job.soulseek, "SoulseekClient", lambda settings: client)
    return client


def test_soulseek_without_place_or_bytes_fails_stalled_when_the_base_expires(
    monkeypatch, tmp_path
):
    updates = []
    install_events_job(monkeypatch, make_song(), {1: slsk_sure(1, "a")})
    client = install_timed_soulseek(monkeypatch, place=-1)

    with pytest.raises(JobError):
        run_music_job(
            soulseek_request(
                tmp_path,
                soulseek=SoulseekSettings(user="yo", password="c", wait_seconds=1),
            ),
            no_progress,
            on_track=updates.append,
        )

    assert client.transfers["a"].cancelled is True
    failed = [update for update in updates if update.phase == jobevents.PHASE_FAILED]
    assert failed and "no envió datos" in failed[-1].error


def test_soulseek_with_a_high_place_keeps_the_turn_past_the_base(monkeypatch, tmp_path):
    install_events_job(monkeypatch, make_song(), {1: slsk_sure(1, "a")})
    client = install_timed_soulseek(monkeypatch, place=10)

    paths = run_music_job(
        soulseek_request(
            tmp_path,
            soulseek=SoulseekSettings(user="yo", password="c", wait_seconds=1),
        ),
        no_progress,
    )

    assert [path.suffix for path in paths] == [".flac"]
    assert client.transfers["a"].cancelled is False


def install_scripted_soulseek(monkeypatch, states):
    """Soulseek con un candidato `a` que recorre los estados indicados."""
    client = ScriptedSlskClient({"a": {"states": states}})
    monkeypatch.setattr(music_job.soulseek, "SoulseekClient", lambda settings: client)
    return client


def test_soulseek_cuts_after_the_bytes_stop_for_the_whole_base(monkeypatch, tmp_path):
    install_events_job(monkeypatch, make_song(), {1: slsk_sure(1, "a")})
    install_scripted_soulseek(
        monkeypatch, [slsk_state("descargando", bytes=100)] * 8
    )
    updates = []

    with pytest.raises(JobError):
        run_music_job(
            soulseek_request(
                tmp_path,
                soulseek=SoulseekSettings(user="yo", password="c", wait_seconds=1),
            ),
            no_progress,
            on_track=updates.append,
        )

    failed = [update for update in updates if update.phase == jobevents.PHASE_FAILED]
    assert failed and "no envió datos" in failed[-1].error


def test_soulseek_does_not_cut_while_bytes_keep_arriving(monkeypatch, tmp_path):
    install_events_job(monkeypatch, make_song(), {1: slsk_sure(1, "a")})
    install_scripted_soulseek(
        monkeypatch,
        [slsk_state("descargando", bytes=10 * number) for number in range(1, 9)],
    )

    paths = run_music_job(
        soulseek_request(
            tmp_path,
            soulseek=SoulseekSettings(user="yo", password="c", wait_seconds=1),
        ),
        no_progress,
    )

    assert [path.suffix for path in paths] == [".flac"]


GATE_DEADLINE = 5.0


def install_gated_search(monkeypatch, resolutions, started):
    """Búsqueda que entrega la pista 2 antes de terminar la 1."""

    class GatedSourceSearch:
        def __init__(self, fetched, choice, *, sources=None, on_warning=None, cancel=None):
            pass

        def search(self, source, indexes, on_track=None):
            if source != SOURCE_YOUTUBE:
                for index in indexes:
                    on_track(index, [])
                return {}
            second = list(resolutions[2].matches)
            on_track(2, second)
            assert started.wait(GATE_DEADLINE), "la descarga de la 2 no arrancó"
            first = list(resolutions[1].matches)
            on_track(1, first)
            return {2: second, 1: first}

    monkeypatch.setattr(music_job.finder, "SourceSearch", GatedSourceSearch)


def install_gated_download(monkeypatch, started, release, fail_error):
    """Descarga que bloquea la pista 2 mientras la 1 se resuelve."""

    def fake_download(
        url, *, output_dir, cookie_source, on_progress, audio_only=False,
        playlist=False, cancel=None, **kwargs
    ):
        if url == "https://malo/1":
            raise DownloadError(fail_error)
        if url == "https://yt/2":
            started.set()
            assert release.wait(GATE_DEADLINE), "la revisión de la 1 no llegó"
        path = Path(output_dir) / f"audio-{url.rsplit('/', 1)[-1]}.webm"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"audio")
        on_progress(StageProgress(fraction=1.0))
        return [DownloadedItem(path=path, info={"abr": 160})]

    monkeypatch.setattr(music_job.downloader, "download", fake_download)


def run_gated_job(monkeypatch, tmp_path, resolution, *, fail_error="", on_review_missing=False):
    """Ejecuta el trabajo y devuelve la fila vista antes de soltar la pista 2."""
    started = threading.Event()
    release = threading.Event()
    resolutions = {1: resolution, 2: sure(2)}
    tracks = (make_track("Uno", number=1), make_track("Dos", number=2))
    install_events_job(monkeypatch, make_album(tracks=tracks), resolutions)
    install_gated_search(monkeypatch, resolutions, started)
    install_gated_download(monkeypatch, started, release, fail_error)
    seen = []

    def on_track(update):
        if (
            update.index == 0
            and update.phase in (jobevents.PHASE_REVIEW, jobevents.PHASE_FAILED)
            and not release.is_set()
        ):
            seen.append((update.phase, update.error, hasattr(update, "reason")))
            release.set()

    kwargs = {} if on_review_missing else {"on_review": lambda items: []}
    run_music_job(
        make_request(tmp_path, source_order=(SOURCE_YOUTUBE,)),
        no_progress,
        on_track=on_track,
        **kwargs,
    )
    return seen


@pytest.mark.parametrize(
    ("resolution", "fail_error", "expected"),
    [
        (missing(1), "", music_job._REVIEW_TEXTS[REVIEW_MISSING]),
        (doubt(1), "", music_job._REVIEW_TEXTS[REVIEW_DOUBT]),
        (sure(1, url="https://malo/1"), "sin vídeo", "sin vídeo"),
    ],
)
def test_early_review_row_is_translated_while_the_other_track_downloads(
    monkeypatch, tmp_path, resolution, fail_error, expected
):
    seen = run_gated_job(monkeypatch, tmp_path, resolution, fail_error=fail_error)

    assert seen == [(jobevents.PHASE_REVIEW, expected, False)]


def test_early_failed_review_without_on_review_uses_the_default_text(
    monkeypatch, tmp_path
):
    seen = run_gated_job(
        monkeypatch,
        tmp_path,
        sure(1, url="https://malo/1"),
        fail_error="",
        on_review_missing=True,
    )

    assert seen == [
        (
            jobevents.PHASE_FAILED,
            music_job._REVIEW_TEXTS[REVIEW_FAILED],
            False,
        )
    ]


def test_a_failing_queue_question_reaches_the_caller(monkeypatch, tmp_path):
    install_soulseek_job(
        monkeypatch, make_song(), {1: queue_resolution(1, "a")}
    )
    client = install_queue_client(monkeypatch)

    def broken(items):
        raise RuntimeError("diálogo roto")

    with pytest.raises(RuntimeError, match="diálogo roto"):
        run_music_job(
            soulseek_request(tmp_path), no_progress, on_queue_choice=broken
        )

    assert client.transfers["a"].cancelled is True


def test_a_failing_track_receiver_reaches_the_caller(monkeypatch, tmp_path):
    install_soulseek_job(monkeypatch, make_song(), {1: slsk_sure(1, "a")})
    install_queue_client(monkeypatch, polls=3)

    def broken(update):
        if update.phase == jobevents.PHASE_QUEUED:
            raise RuntimeError("tabla rota")

    with pytest.raises(RuntimeError, match="tabla rota"):
        run_music_job(
            soulseek_request(
                tmp_path,
                soulseek=SoulseekSettings(user="yo", password="c", wait_seconds=1),
            ),
            no_progress,
            on_track=broken,
        )


def test_the_rest_keeps_downloading_while_the_queue_question_is_open(
    monkeypatch, tmp_path,
):
    released = threading.Event()
    done_second = threading.Event()

    class GatedClient:
        def __init__(self):
            self.transfers = {}

        def start_download(self, user, path, local, size):
            transfer = GatedTransfer(local, path, released)
            self.transfers[path] = transfer
            return transfer

        def close(self):
            pass

    class GatedTransfer:
        def __init__(self, local, path, release):
            self._local = Path(local)
            self._path = path
            self._release = release
            self.cancelled = False

        def finished(self):
            return self._path == "b" or self._release.is_set()

        def state(self):
            return TransferState("en-cola", 0, 1000, 0, -1, "")

        def cancel(self):
            self.cancelled = True

        def result(self):
            self._local.write_bytes(b"audio")
            return self._local

    install_soulseek_job(
        monkeypatch,
        make_album(tracks=(make_track("Uno", number=1), make_track("Dos", number=2))),
        {1: queue_resolution(1, "a"), 2: slsk_sure(2, "b")},
    )
    client = GatedClient()
    monkeypatch.setattr(music_job.soulseek, "SoulseekClient", lambda settings: client)
    monkeypatch.setattr(music_job, "SOULSEEK_QUEUE_GRACE_SECONDS", 0)
    monkeypatch.setattr(music_job.slsk_batch, "POLL_SECONDS", 0)

    def on_track(update):
        if update.index == 1 and update.phase == jobevents.PHASE_DONE:
            done_second.set()

    def answer(items):
        assert done_second.wait(5), "la otra pista no siguió bajando"
        released.set()
        return QUEUE_WAIT

    paths = run_music_job(
        soulseek_request(tmp_path),
        no_progress,
        on_queue_choice=answer,
        on_track=on_track,
    )

    assert [path.suffix for path in paths] == [".flac", ".flac"]


def test_failed_tracks_do_not_raise_the_progress_bar(monkeypatch, tmp_path):
    failed = {"states": [], "error": SoulseekError("rejected", "rechazada")}
    plans = {f"s{index}": failed for index in range(1, 16)}
    plans["s16"] = {"states": [slsk_state("en-cola")] * 12}
    resolutions = {index: slsk_sure(index, f"s{index}") for index in range(1, 17)}
    install_events_job(monkeypatch, make_album(tracks=tuple(
        make_track(f"T{index}", number=index) for index in range(1, 17)
    )), resolutions, plans)
    fractions = []

    run_music_job(soulseek_request(tmp_path), lambda item: fractions.append(item.fraction))

    assert max(fractions[:-1]) < 0.5
    assert 1.0 not in fractions
    assert fractions[-1] == pytest.approx(1 / 16)


def test_retry_removes_the_flac_mark_when_an_mp3_appears(monkeypatch, tmp_path):
    fetched = make_album()
    install_slsk_client(monkeypatch)
    install_tag_audio(monkeypatch)
    install_resolve(monkeypatch, {1: slsk_sure(1, "a")})
    retry = make_retry(
        tmp_path,
        fetched,
        [music_job.RetryTrack(1, music_job.RETRY_ALL)],
        source_order=(SOURCE_SOULSEEK,),
        soulseek=SETTINGS,
    )
    flac_folder = retry.destination.with_name("Artista - 2000 - Disco [FLAC]")
    retry.destination.rename(flac_folder)
    retry = music_job.MusicRetry(**{**retry.__dict__, "destination": flac_folder})
    (flac_folder / "02 - Artista - Dos.mp3").write_bytes(b"mp3")

    paths = music_job.run_music_retry(retry, lambda p: None)

    assert paths[0].parent.name == "Artista - 2000 - Disco"
    assert not flac_folder.exists()


def test_retry_all_without_soulseek_account_skips_it(monkeypatch, tmp_path):
    fetched = make_album()
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {1: sure(1)})
    retry = make_retry(
        tmp_path,
        fetched,
        [music_job.RetryTrack(1, music_job.RETRY_ALL)],
        source_order=(SOURCE_SOULSEEK, SOURCE_YOUTUBE),
        soulseek=None,
    )
    warnings = []

    paths = music_job.run_music_retry(
        retry, lambda p: None, on_warning=warnings.append
    )

    assert "Soulseek está activado sin cuenta; se salta." in warnings
    assert [path.suffix for path in paths] == [".mp3"]


def test_retry_warns_when_the_cover_cannot_be_downloaded(monkeypatch, tmp_path):
    fetched = make_album()
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_web(monkeypatch, fail_urls=("https://img/portada.jpg",))
    install_resolve(monkeypatch, {1: sure(1)})
    retry = make_retry(
        tmp_path,
        fetched,
        [music_job.RetryTrack(1, music_job.RETRY_ALL)],
    )
    retry = music_job.MusicRetry(
        **{**retry.__dict__, "cover_url": "https://img/portada.jpg"}
    )
    warnings = []

    music_job.run_music_retry(retry, lambda p: None, on_warning=warnings.append)

    assert "No se pudo bajar la portada; se sigue sin ella." in warnings


# --- callbacks y esperas protegidos por cerrojo ------------------------------


def test_progress_reporter_uses_the_shared_lock():
    lock = threading.Lock()
    calls = []
    reporter = music_job._ProgressReporter(calls.append, 1, False, False, lock)
    lock.acquire()
    thread = threading.Thread(target=lambda: reporter.track("download", 1, 0.5))
    thread.start()
    try:
        assert thread.is_alive()
    finally:
        lock.release()
    thread.join(2)
    assert calls


def test_track_events_uses_the_shared_lock():
    lock = threading.Lock()
    events = music_job._TrackEvents(lambda update: None, lock)
    events.register([music_job._TrackContext(
        track=make_track("Uno"),
        index=1,
        total=1,
        work=Path("w"),
        destination=Path("d"),
        tags=None,
        cover=None,
    )], "Artista")
    lock.acquire()
    thread = threading.Thread(target=lambda: events.phase(1, jobevents.PHASE_DONE))
    thread.start()
    try:
        assert thread.is_alive()
    finally:
        lock.release()
    thread.join(2)


def test_retry_gate_updates_ytdlp_only_once(monkeypatch):
    updates = []
    gate = music_job._RetryGate(lambda: updates.append(1) or True)

    def fails(url, **kwargs):
        raise DownloadError("403")

    monkeypatch.setattr(music_job.downloader, "download", fails)
    errors = []

    def run():
        try:
            gate.download(
                "https://y/1",
                output_dir=Path("w"),
                cookie_source=NO_COOKIES,
                on_progress=lambda progress: None,
                cancel=None,
            )
        except DownloadError as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(2)

    assert updates == [1]
    assert len(errors) == 2


def test_workdir_cleanup_failure_is_warned(monkeypatch, tmp_path):
    fetched = make_song()
    install_fetch(monkeypatch, fetched, service="spotify")
    install_web(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    install_resolve(monkeypatch, {1: sure(1)})

    def broken(path):
        raise OSError("ocupada")

    monkeypatch.setattr(music_job.shutil, "rmtree", broken)
    warnings = []

    run_music_job(
        make_request(
            tmp_path, url="https://open.spotify.com/track/abcdefghijklmnopqrstuv"
        ),
        no_progress,
        on_warning=warnings.append,
    )

    assert any("No se pudo borrar la carpeta temporal" in text for text in warnings)


def test_queue_gate_is_created_once_per_job(monkeypatch, tmp_path):
    tracks = (make_track("Uno", number=1), make_track("Dos", number=2))
    install_soulseek_job(
        monkeypatch, make_album(tracks=tracks), {1: slsk_sure(1), 2: slsk_sure(2)}
    )
    real = music_job._QueueGate
    created = []

    class Counting(real):
        def __init__(self, job):
            created.append(self)
            super().__init__(job)

    monkeypatch.setattr(music_job, "_QueueGate", Counting)

    run_music_job(soulseek_request(tmp_path), no_progress)

    assert len(created) == 1


# --- SoundCloud y álbumes de YouTube Music --------------------------------


def test_fetch_release_reads_soundcloud(monkeypatch, tmp_path):
    fetched = make_album()
    calls = []
    monkeypatch.setattr(
        music_job.soundcloud, "fetch_release", lambda url: calls.append(url) or fetched
    )
    request = make_request(tmp_path, url="https://soundcloud.com/a/sets/b")
    notices = []

    assert music_job._fetch_release(request, notices.append) is fetched
    assert calls == [request.url]
    assert notices == ["Leyendo datos de SoundCloud…"]


def test_fetch_release_reads_ytmusic_album(monkeypatch, tmp_path):
    fetched = make_album()
    calls = []
    monkeypatch.setattr(
        music_job.ytmusic, "fetch_album", lambda url: calls.append(url) or fetched
    )
    request = make_request(
        tmp_path, url="https://music.youtube.com/playlist?list=OLAK5uy_abc"
    )
    notices = []

    assert music_job._fetch_release(request, notices.append) is fetched
    assert calls == [request.url]
    assert notices == ["Leyendo datos de YouTube Music…"]


@pytest.mark.parametrize(
    ("service", "url"),
    [
        ("soundcloud", "https://soundcloud.com/a/b"),
        ("ytmusic", "https://music.youtube.com/browse/MPREb_abc"),
    ],
)
def test_fetch_release_wraps_service_errors(monkeypatch, tmp_path, service, url):
    error = (
        music_job.soundcloud.SoundCloudError("sin datos")
        if service == "soundcloud"
        else music_job.ytmusic.YTMusicError("sin datos")
    )

    def fail(_url):
        raise error

    target = getattr(music_job, service)
    monkeypatch.setattr(
        target, "fetch_album" if service == "ytmusic" else "fetch_release", fail
    )

    with pytest.raises(JobError) as excinfo:
        music_job._fetch_release(make_request(tmp_path, url=url), lambda text: None)

    assert str(excinfo.value) == "sin datos"


def test_soundcloud_release_downloads_its_source_urls_without_searching(
    monkeypatch, tmp_path
):
    tracks = (
        make_track(
            "Uno",
            number=1,
            source_url="https://soundcloud.com/a/uno",
            source=SOURCE_SOUNDCLOUD,
        ),
    )
    fetched = make_album(tracks=tracks)
    install_fetch(monkeypatch, fetched, service="soundcloud")
    install_web(monkeypatch)
    install_preview(monkeypatch)
    install_download(monkeypatch)
    install_convert_to_mp3(monkeypatch)
    install_export_cookies(monkeypatch)
    searched = []

    class FakeSourceSearch:
        def __init__(self, *args, **kwargs):
            pass

        def search(self, *args, **kwargs):
            searched.append(True)

    monkeypatch.setattr(music_job.finder, "SourceSearch", FakeSourceSearch)

    paths = run_music_job(
        make_request(tmp_path, url="https://soundcloud.com/a/sets/b"),
        no_progress,
    )

    assert searched == []
    assert len(paths) == 1
    assert paths[0].suffix == ".mp3"
