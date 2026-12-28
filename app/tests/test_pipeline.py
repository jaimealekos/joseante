"""Pruebas del módulo pipeline: recorrido completo sin red ni procesos reales."""

import threading
from pathlib import Path

import pytest

from joseante import pipeline
from joseante.album import UNKNOWN_ARTIST
from joseante.converter import ConversionError, VideoInfo
from joseante.cookies import CookieSource
from joseante.downloader import DownloadError, DownloadedItem
from joseante.encoders import CANDIDATES
from joseante.pipeline import JobError, JobRequest, unique_destination
from joseante.progress import StageProgress

NO_COOKIES = CookieSource("none", "")
FILE_COOKIES = CookieSource("file", "C:/cookies.txt")
NVENC = CANDIDATES[0]


def make_request(tmp_path, **overrides):
    """JobRequest con valores válidos y los campos que indique la prueba."""
    params = {
        "url": "https://ejemplo/v",
        "output_dir": tmp_path / "destino",
        "cookie_source": NO_COOKIES,
    }
    params.update(overrides)
    return JobRequest(**params)


def make_item(tmp_path, name, *, info=None, thumbnail=None):
    """DownloadedItem con su fichero real y, si se pide, su miniatura."""
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"descargado")
    thumb = None
    if thumbnail is not None:
        thumb = tmp_path / thumbnail
        thumb.parent.mkdir(parents=True, exist_ok=True)
        thumb.write_bytes(b"portada")
    return DownloadedItem(path=path, info=dict(info or {}), thumbnail=thumb)


def install_cookies(monkeypatch, **_kwargs):
    """Fija el codificador que verá el trabajo de vídeo (las cookies van en la petición)."""
    install_encoder(monkeypatch, NVENC)


def install_encoder(monkeypatch, encoder):
    """Fija el codificador que verá el trabajo de vídeo."""
    monkeypatch.setattr(pipeline.encoders, "cached", lambda *a, **k: encoder)


def install_download(monkeypatch, items, *, progress=(), error=None):
    """Sustituye downloader.download; registra sus argumentos."""
    calls = []

    def fake_download(
        url,
        *,
        output_dir,
        cookie_source,
        on_progress,
        audio_only=False,
        playlist=False,
        with_thumbnail=False,
        prefer_h264=False,
        video_quality="max",
        subtitles=False,
        subtitle_langs="es,en",
        section_from="",
        section_to="",
        cancel=None,
        on_title=None,
    ):
        calls.append(
            {
                "url": url,
                "output_dir": output_dir,
                "cookie_source": cookie_source,
                "audio_only": audio_only,
                "playlist": playlist,
                "with_thumbnail": with_thumbnail,
                "prefer_h264": prefer_h264,
                "video_quality": video_quality,
                "subtitles": subtitles,
                "subtitle_langs": subtitle_langs,
                "section_from": section_from,
                "section_to": section_to,
                "cancel": cancel,
                "on_title": on_title,
            }
        )
        for entry in progress:
            on_progress(entry)
        if error is not None:
            raise error
        on_progress(StageProgress(fraction=1.0))
        return items

    monkeypatch.setattr(pipeline.downloader, "download", fake_download)
    return calls


def install_convert(monkeypatch, *, progress=(), error=None, returns=None):
    """Sustituye converter.convert y crea el MP4 final por defecto."""
    calls = []

    def fake_convert(input_path, *, output_dir, on_progress, encoder=None, cancel=None):
        calls.append(
            {
                "input_path": input_path,
                "output_dir": output_dir,
                "encoder": encoder,
                "cancel": cancel,
            }
        )
        for entry in progress:
            on_progress(entry)
        if error is not None:
            raise error
        output = (
            returns if returns is not None else output_dir / (input_path.stem + ".mp4")
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"convertido")
        on_progress(StageProgress(fraction=1.0))
        return output

    monkeypatch.setattr(pipeline.converter, "convert", fake_convert)
    return calls


def install_convert_to_mp3(monkeypatch, *, progress=(), error=None):
    """Sustituye converter.convert_to_mp3 y crea el MP3 de salida."""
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
    ):
        calls.append(
            {
                "input_path": input_path,
                "output_path": output_path,
                "bitrate": bitrate,
                "source_kbps": source_kbps,
                "tags": tags,
                "cover": cover,
                "cancel": cancel,
            }
        )
        for entry in progress:
            on_progress(entry)
        if error is not None:
            raise error
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"mp3")
        on_progress(StageProgress(fraction=1.0))
        return output_path

    monkeypatch.setattr(pipeline.converter, "convert_to_mp3", fake_convert_to_mp3)
    return calls


def test_unique_destination_free_path_is_unchanged(tmp_path):
    target = tmp_path / "video.mp4"

    assert unique_destination(target) == target


def test_unique_destination_adds_increasing_suffixes(tmp_path):
    target = tmp_path / "video.mp4"
    target.write_text("ocupado")
    (tmp_path / "video (1).mp4").write_text("ocupado")

    assert unique_destination(target) == tmp_path / "video (2).mp4"


# 1. Vídeo suelto.
def test_video_single_returns_converted_with_monotonic_progress(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/video.mkv")
    download_calls = install_download(
        monkeypatch,
        [item],
        progress=[StageProgress(fraction=0.0), StageProgress(fraction=0.5)],
    )
    convert_calls = install_convert(monkeypatch)
    received = []

    result = pipeline.run_job(make_request(tmp_path), received.append)

    assert result == [tmp_path / "destino" / "video.mp4"]
    assert download_calls[0]["audio_only"] is False
    assert download_calls[0]["playlist"] is False
    assert download_calls[0]["with_thumbnail"] is False
    assert download_calls[0]["prefer_h264"] is False
    assert len(convert_calls) == 1
    assert convert_calls[0]["encoder"] == NVENC
    fractions = [entry.fraction for entry in received]
    assert fractions == pytest.approx([0.0, 0.35, 0.7, 1.0])
    assert all(a <= b for a, b in zip(fractions, fractions[1:]))
    assert {"download", "convert"} <= {entry.stage for entry in received}


def test_video_without_encoder_keeps_download_and_warns(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    install_encoder(monkeypatch, None)
    item = make_item(tmp_path, "destino/video.webm")
    download_calls = install_download(monkeypatch, [item])
    convert_calls = install_convert(monkeypatch)
    monkeypatch.setattr(
        pipeline.converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("vp9", "opus", 60.0),
    )
    notices = []

    result = pipeline.run_job(
        make_request(tmp_path),
        lambda progress: None,
        on_notice=notices.append,
    )

    assert result == [item.path]
    assert item.path.exists()
    assert download_calls[0]["prefer_h264"] is True
    assert convert_calls == []
    assert notices == [
        "Sin codificador H.264 por hardware: el vídeo queda en su formato "
        "original (vp9)."
    ]


def test_video_without_encoder_still_remuxes_h264(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    install_encoder(monkeypatch, None)
    item = make_item(tmp_path, "destino/video.mkv")
    install_download(monkeypatch, [item])
    convert_calls = install_convert(monkeypatch)
    monkeypatch.setattr(
        pipeline.converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("h264", "aac", 60.0),
    )
    notices = []

    result = pipeline.run_job(
        make_request(tmp_path),
        lambda progress: None,
        on_notice=notices.append,
    )

    assert result == [tmp_path / "destino" / "video.mp4"]
    assert convert_calls[0]["encoder"] is None
    assert notices == []


# 2. Playlist de vídeos.
def test_video_playlist_converts_each_item_in_order(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    items = [
        make_item(tmp_path, f"destino/v{i}.mkv", info={"playlist_index": i})
        for i in (1, 2, 3)
    ]
    download_calls = install_download(monkeypatch, items)
    convert_calls = install_convert(monkeypatch, progress=[StageProgress(fraction=0.5)])
    received = []

    result = pipeline.run_job(
        make_request(tmp_path, playlist=True), received.append
    )

    assert download_calls[0]["playlist"] is True
    assert [call["input_path"] for call in convert_calls] == [item.path for item in items]
    assert result == [tmp_path / "destino" / f"v{i}.mp4" for i in (1, 2, 3)]
    messages = [entry.message for entry in received if entry.stage == "convert"]
    # Cada elemento avisa dos veces (parcial y final); el texto no cambia.
    assert list(dict.fromkeys(messages)) == [
        "Elemento 1/3",
        "Elemento 2/3",
        "Elemento 3/3",
    ]

    fractions = [entry.fraction for entry in received]
    assert all(a <= b for a, b in zip(fractions, fractions[1:]))
    # Cada elemento aporta dos avisos: el parcial (0.5) y el final (1.0).
    convert_fractions = [entry.fraction for entry in received if entry.stage == "convert"]
    assert convert_fractions == pytest.approx([0.75, 0.8, 0.85, 0.9, 0.95, 1.0])
    # Elemento 2 (index 1): 0.7 + (1 + 0.5)/3 * 0.3, no el mutante (0 + 0.5)/3.
    assert convert_fractions[2] == pytest.approx(
        pipeline.DOWNLOAD_WEIGHT
        + (1 + 0.5) / 3 * pipeline.CONVERT_WEIGHT
    )


# 3. El alcance de lista también se pide al bajar solo audio.
def test_playlist_scope_applies_to_audio(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/a.webm")
    download_calls = install_download(monkeypatch, [item])
    install_convert_to_mp3(monkeypatch)

    pipeline.run_job(
        make_request(tmp_path, audio_only=True, playlist=True),
        lambda progress: None,
    )

    assert download_calls[0]["audio_only"] is True
    assert download_calls[0]["playlist"] is True
    assert download_calls[0]["with_thumbnail"] is True


# 4. El alcance «álbum» no convierte un trabajo de vídeo en álbum.
def test_album_scope_does_not_apply_to_video(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/a.mkv")
    download_calls = install_download(monkeypatch, [item])
    install_convert(monkeypatch)

    pipeline.run_job(
        make_request(tmp_path, album=True, playlist=True),
        lambda progress: None,
    )

    assert download_calls[0]["playlist"] is True
    assert download_calls[0]["with_thumbnail"] is False


# 5. MP3 suelto.
def test_single_mp3_removes_downloaded_and_tags_nothing(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/cancion.webm")
    download_calls = install_download(monkeypatch, [item])
    mp3_calls = install_convert_to_mp3(monkeypatch)
    received = []

    result = pipeline.run_job(
        make_request(tmp_path, audio_only=True, mp3_bitrate="192"),
        received.append,
    )

    assert download_calls[0]["audio_only"] is True
    assert download_calls[0]["playlist"] is False
    assert result == [tmp_path / "destino" / "cancion.mp3"]
    assert mp3_calls[0]["output_path"] == tmp_path / "destino" / "cancion.mp3"
    assert mp3_calls[0]["bitrate"] == "192"
    assert mp3_calls[0]["tags"].title == "Sin título"
    assert mp3_calls[0]["tags"].artist == "Desconocido"
    assert mp3_calls[0]["cover"] is None
    assert not item.path.exists()
    assert {entry.stage for entry in received} == {"download", "mp3"}


def test_single_mp3_removes_existing_thumbnail(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/cancion.webm", thumbnail="destino/cancion.jpg")
    install_download(monkeypatch, [item])
    install_convert_to_mp3(monkeypatch)

    result = pipeline.run_job(
        make_request(tmp_path, audio_only=True), lambda progress: None
    )

    assert result == [tmp_path / "destino" / "cancion.mp3"]
    assert not item.path.exists()
    assert not item.thumbnail.exists()


def test_original_audio_is_tagged_without_mp3_conversion(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    item = make_item(
        tmp_path,
        "destino/cancion.webm",
        thumbnail="destino/cancion.jpg",
        info={
            "track": "Canción",
            "artist": "Artista",
            "album": "Disco",
            "release_year": 2020,
        },
    )
    install_download(monkeypatch, [item])
    monkeypatch.setattr(
        pipeline.converter,
        "convert_to_mp3",
        lambda *args, **kwargs: pytest.fail("no debe convertir a MP3"),
    )
    calls = []

    def fake_tag_audio(
        input_path,
        *,
        output_path,
        tags,
        cover=None,
        on_progress=None,
        cancel=None,
    ):
        calls.append(
            {
                "input_path": input_path,
                "output_path": output_path,
                "tags": tags,
                "cover": cover,
            }
        )
        output_path.write_bytes(b"etiquetado")
        if on_progress is not None:
            on_progress(StageProgress(fraction=1.0))
        return output_path

    monkeypatch.setattr(pipeline.converter, "tag_audio", fake_tag_audio)

    result = pipeline.run_job(
        make_request(tmp_path, audio_only=True, audio_format="original"),
        lambda progress: None,
    )

    assert result == [item.path]
    assert item.path.read_bytes() == b"etiquetado"
    assert calls[0]["input_path"] == item.path
    assert calls[0]["tags"].title == "Canción"
    assert calls[0]["tags"].artist == "Artista"
    assert calls[0]["tags"].album == "Disco"
    assert calls[0]["tags"].year == "2020"
    assert calls[0]["cover"] == item.thumbnail
    assert not item.thumbnail.exists()


# 6. `abr` numérico se pasa como source_kbps.
def test_source_kbps_uses_numeric_abr(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/a.webm", info={"abr": 129.5})
    install_download(monkeypatch, [item])
    mp3_calls = install_convert_to_mp3(monkeypatch)

    pipeline.run_job(make_request(tmp_path, audio_only=True), lambda progress: None)

    assert mp3_calls[0]["source_kbps"] == 129.5


@pytest.mark.parametrize("info", [{}, {"abr": True}, {"abr": "129"}, {"abr": 0}])
def test_source_kbps_is_none_without_numeric_positive_abr(monkeypatch, tmp_path, info):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/a.webm", info=info)
    install_download(monkeypatch, [item])
    mp3_calls = install_convert_to_mp3(monkeypatch)

    pipeline.run_job(make_request(tmp_path, audio_only=True), lambda progress: None)

    assert mp3_calls[0]["source_kbps"] is None


# 7. Álbum: portada común y borrado de intermedios.
def test_album_uses_shared_cover_and_removes_intermediates(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    first = make_item(
        tmp_path,
        "destino/01.webm",
        info={"playlist_index": 1, "artist": "A", "title": "Uno"},
    )
    second = make_item(
        tmp_path,
        "destino/02.webm",
        thumbnail="destino/02.jpg",
        info={"playlist_index": 2, "artist": "A", "title": "Dos"},
    )
    install_download(monkeypatch, [first, second])
    mp3_calls = install_convert_to_mp3(monkeypatch)

    result = pipeline.run_job(
        make_request(tmp_path, audio_only=True, album=True, playlist=True),
        lambda progress: None,
    )

    assert len(mp3_calls) == 2
    assert {call["cover"] for call in mp3_calls} == {second.thumbnail}
    assert all(call["tags"].total == 2 for call in mp3_calls)
    assert [call["output_path"].name for call in mp3_calls] == [
        "01 - A - Uno.mp3",
        "02 - A - Dos.mp3",
    ]
    assert result == [call["output_path"] for call in mp3_calls]
    assert not first.path.exists()
    assert not second.path.exists()
    assert not second.thumbnail.exists()


# 8. Álbum sin playlist_index: número de pista por posición.
def test_album_track_numbers_fall_back_to_position(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    items = [
        make_item(tmp_path, f"destino/p{i}.webm", info={"artist": "A", "title": f"T{i}"})
        for i in (1, 2)
    ]
    install_download(monkeypatch, items)
    mp3_calls = install_convert_to_mp3(monkeypatch)

    pipeline.run_job(
        make_request(tmp_path, audio_only=True, album=True, playlist=True),
        lambda progress: None,
    )

    assert [call["tags"].track for call in mp3_calls] == [1, 2]


def test_album_cover_still_exists_on_every_track(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    first = make_item(
        tmp_path,
        "destino/01.webm",
        info={"playlist_index": 1, "artist": "A", "title": "Uno"},
    )
    second = make_item(
        tmp_path,
        "destino/02.webm",
        thumbnail="destino/02.jpg",
        info={"playlist_index": 2, "artist": "A", "title": "Dos"},
    )
    install_download(monkeypatch, [first, second])
    cover_alive = []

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
    ):
        cover_alive.append(cover is not None and cover.exists())
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"mp3")
        return output_path

    monkeypatch.setattr(pipeline.converter, "convert_to_mp3", fake_convert_to_mp3)

    pipeline.run_job(
        make_request(tmp_path, audio_only=True, album=True, playlist=True),
        lambda progress: None,
    )

    assert cover_alive == [True, True]


def test_album_without_thumbnails_passes_none_cover(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    items = [
        make_item(
            tmp_path,
            f"destino/p{i}.webm",
            info={"artist": "A", "title": f"T{i}"},
        )
        for i in (1, 2)
    ]
    install_download(monkeypatch, items)
    mp3_calls = install_convert_to_mp3(monkeypatch)

    pipeline.run_job(
        make_request(tmp_path, audio_only=True, album=True, playlist=True),
        lambda progress: None,
    )

    assert len(mp3_calls) == 2
    assert all(call["cover"] is None for call in mp3_calls)


def test_album_puts_tracks_in_subfolder_from_first_track(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    first = make_item(
        tmp_path,
        "destino/p1.webm",
        info={
            "artist": "Artista",
            "album": "Mi Disco",
            "upload_date": "20240102",
            "title": "Primera",
        },
    )
    second = make_item(
        tmp_path,
        "destino/p2.webm",
        info={"artist": "Artista", "title": "Segunda"},
    )
    install_download(monkeypatch, [first, second])
    mp3_calls = install_convert_to_mp3(monkeypatch)

    result = pipeline.run_job(
        make_request(tmp_path, audio_only=True, album=True, playlist=True),
        lambda progress: None,
    )

    album_dir = tmp_path / "destino" / "Artista - 2024 - Mi Disco"
    assert album_dir.is_dir()
    assert all(call["output_path"].parent == album_dir for call in mp3_calls)
    assert result == [
        album_dir / "01 - Artista - Primera.mp3",
        album_dir / "02 - Artista - Segunda.mp3",
    ]
    # Nada suelto en output_dir: los descargados se borran y no hay MP3 allí.
    assert not any(
        path.is_file() and path.suffix == ".mp3"
        for path in (tmp_path / "destino").iterdir()
    )


def test_album_without_choice_unifies_artist_to_first_candidate(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    first = make_item(
        tmp_path,
        "destino/p1.webm",
        info={
            "artist": "Artista",
            "album": "Mi Disco",
            "upload_date": "20240102",
            "title": "Primera",
        },
    )
    second = make_item(
        tmp_path,
        "destino/p2.webm",
        info={
            "artist": "Otro Artista",
            "album": "Otro Disco",
            "upload_date": "20190101",
            "title": "Segunda",
        },
    )
    install_download(monkeypatch, [first, second])
    mp3_calls = install_convert_to_mp3(monkeypatch)

    result = pipeline.run_job(
        make_request(tmp_path, audio_only=True, album=True, playlist=True),
        lambda progress: None,
    )

    album_dir = tmp_path / "destino" / "Artista - 2024 - Mi Disco"
    assert all(call["output_path"].parent == album_dir for call in mp3_calls)
    assert [call["tags"].artist for call in mp3_calls] == ["Artista", "Artista"]
    assert result == [
        album_dir / "01 - Artista - Primera.mp3",
        album_dir / "02 - Artista - Segunda.mp3",
    ]


def test_album_reuses_existing_subfolder(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    album_dir = tmp_path / "destino" / "Artista"
    album_dir.mkdir(parents=True)
    keep = album_dir / "ya-existe.txt"
    keep.write_bytes(b"no debe borrarse")
    item = make_item(
        tmp_path, "destino/p1.webm", info={"artist": "Artista", "title": "Uno"}
    )
    install_download(monkeypatch, [item])
    install_convert_to_mp3(monkeypatch)

    result = pipeline.run_job(
        make_request(tmp_path, audio_only=True, album=True, playlist=True),
        lambda progress: None,
    )

    assert result == [album_dir / "01 - Artista - Uno.mp3"]
    assert keep.exists()


# --- artista común del álbum ----------------------------------------------


def test_album_no_candidates_keeps_unknown_and_skips_callback(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    items = [
        make_item(tmp_path, f"destino/p{i}.webm", info={"title": f"T{i}"})
        for i in (1, 2)
    ]
    install_download(monkeypatch, items)
    mp3_calls = install_convert_to_mp3(monkeypatch)
    choices = []

    result = pipeline.run_job(
        make_request(tmp_path, audio_only=True, album=True, playlist=True),
        lambda progress: None,
        on_choose_artist=lambda candidates: choices.append(candidates) or "No",
    )

    assert choices == []
    assert [call["tags"].artist for call in mp3_calls] == [
        UNKNOWN_ARTIST,
        UNKNOWN_ARTIST,
    ]
    album_dir = tmp_path / "destino" / UNKNOWN_ARTIST
    assert result == [
        album_dir / "01 - Desconocido - T1.mp3",
        album_dir / "02 - Desconocido - T2.mp3",
    ]


def test_album_single_candidate_unifies_unknown_tracks(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    first = make_item(tmp_path, "destino/p1.webm", info={"artist": "A", "title": "Uno"})
    second = make_item(tmp_path, "destino/p2.webm", info={"title": "Dos"})
    install_download(monkeypatch, [first, second])
    mp3_calls = install_convert_to_mp3(monkeypatch)
    choices = []

    result = pipeline.run_job(
        make_request(tmp_path, audio_only=True, album=True, playlist=True),
        lambda progress: None,
        on_choose_artist=lambda candidates: choices.append(candidates) or "X",
    )

    assert choices == []
    assert [call["tags"].artist for call in mp3_calls] == ["A", "A"]
    album_dir = tmp_path / "destino" / "A"
    assert result == [
        album_dir / "01 - A - Uno.mp3",
        album_dir / "02 - A - Dos.mp3",
    ]


def test_album_multiple_candidates_uses_callback_choice(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    first = make_item(
        tmp_path,
        "destino/p1.webm",
        info={"artist": "Otro", "title": "Otro - Canción", "playlist_index": 1},
    )
    second = make_item(
        tmp_path,
        "destino/p2.webm",
        info={"artist": "Tercero", "title": "Otra", "playlist_index": 2},
    )
    install_download(monkeypatch, [first, second])
    mp3_calls = install_convert_to_mp3(monkeypatch)
    seen = []

    result = pipeline.run_job(
        make_request(tmp_path, audio_only=True, album=True, playlist=True),
        lambda progress: None,
        on_choose_artist=lambda candidates: seen.append(candidates) or "Elegido",
    )

    assert seen == [[("Otro", 1), ("Tercero", 1)]]
    assert [call["tags"].artist for call in mp3_calls] == ["Elegido", "Elegido"]
    # El título se limpia con el artista propio de la pista, no con el elegido.
    assert [call["tags"].title for call in mp3_calls] == ["Canción", "Otra"]
    album_dir = tmp_path / "destino" / "Elegido"
    assert result == [
        album_dir / "01 - Elegido - Canción.mp3",
        album_dir / "02 - Elegido - Otra.mp3",
    ]


@pytest.mark.parametrize("choice", [None, "", "   "], ids=["none", "vacio", "espacios"])
def test_album_blank_artist_choice_cancels_and_cleans(monkeypatch, tmp_path, choice):
    install_cookies(monkeypatch)
    first = make_item(
        tmp_path,
        "destino/p1.webm",
        thumbnail="destino/p1.jpg",
        info={"artist": "A", "title": "Uno"},
    )
    second = make_item(
        tmp_path,
        "destino/p2.webm",
        thumbnail="destino/p2.jpg",
        info={"artist": "B", "title": "Dos"},
    )
    install_download(monkeypatch, [first, second])
    mp3_calls = install_convert_to_mp3(monkeypatch)

    with pytest.raises(JobError) as excinfo:
        pipeline.run_job(
            make_request(tmp_path, audio_only=True, album=True, playlist=True),
            lambda progress: None,
            on_choose_artist=lambda candidates: choice,
        )

    assert str(excinfo.value) == "cancelado"
    assert mp3_calls == []
    assert not first.path.exists()
    assert not second.path.exists()
    assert not first.thumbnail.exists()
    assert not second.thumbnail.exists()


@pytest.mark.parametrize(
    "overrides", [{}, {"audio_only": True}], ids=["video", "mp3-suelto"]
)
def test_choose_artist_not_called_outside_album_mode(
    monkeypatch, tmp_path, overrides
):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/v.mkv", info={"artist": "A", "title": "X"})
    install_download(monkeypatch, [item])
    if overrides.get("audio_only"):
        install_convert_to_mp3(monkeypatch)
    else:
        install_convert(monkeypatch)

    pipeline.run_job(
        make_request(tmp_path, **overrides),
        lambda progress: None,
        on_choose_artist=lambda candidates: pytest.fail("no debe pedir artista"),
    )


# 9. Colisión de nombre en destino.
def test_mp3_collision_avoids_existing_file(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/cancion.webm")
    destino = tmp_path / "destino"
    (destino / "cancion.mp3").write_bytes(b"existente")
    install_download(monkeypatch, [item])
    mp3_calls = install_convert_to_mp3(monkeypatch)

    result = pipeline.run_job(
        make_request(tmp_path, audio_only=True), lambda progress: None
    )

    assert result == [destino / "cancion (1).mp3"]
    assert mp3_calls[0]["output_path"] == destino / "cancion (1).mp3"


# 10. El intermedio descargado se borra siempre que la conversión dé otro fichero.
def test_video_removes_the_downloaded_intermediate(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/video.mkv")
    install_download(monkeypatch, [item])
    install_convert(monkeypatch)

    result = pipeline.run_job(make_request(tmp_path), lambda progress: None)

    assert result == [tmp_path / "destino" / "video.mp4"]
    assert not item.path.exists()


def test_video_keeps_the_file_when_it_is_already_the_final(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/video.mp4")
    install_download(monkeypatch, [item])
    install_convert(monkeypatch, returns=item.path)

    result = pipeline.run_job(make_request(tmp_path), lambda progress: None)

    assert result == [item.path]
    assert item.path.exists()


# 11. Cookies.
def test_file_cookie_source_reaches_download(monkeypatch, tmp_path):
    install_encoder(monkeypatch, NVENC)
    item = make_item(tmp_path, "destino/v.mkv")
    download_calls = install_download(monkeypatch, [item])
    install_convert(monkeypatch)

    pipeline.run_job(
        make_request(tmp_path, cookie_source=FILE_COOKIES),
        lambda progress: None,
    )

    assert download_calls[0]["cookie_source"] == FILE_COOKIES


# 12. Reintento tras actualizar.
def test_download_retries_once_after_update(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/v.mkv")
    attempts = []
    retries = []

    def fake_download(
        url,
        *,
        output_dir,
        cookie_source,
        on_progress,
        audio_only=False,
        playlist=False,
        with_thumbnail=False,
        prefer_h264=False,
        video_quality="max",
        subtitles=False,
        subtitle_langs="es,en",
        section_from="",
        section_to="",
        cancel=None,
        on_title=None,
    ):
        attempts.append(1)
        if len(attempts) == 1:
            raise DownloadError("fallo temporal")
        return [item]

    monkeypatch.setattr(pipeline.downloader, "download", fake_download)
    install_convert(monkeypatch)

    result = pipeline.run_job(
        make_request(tmp_path),
        lambda progress: None,
        on_retry_update=lambda: retries.append(1) or True,
    )

    assert result == [tmp_path / "destino" / "v.mp4"]
    assert len(retries) == 1
    assert len(attempts) == 2


def test_download_retry_denied_raises_without_second_attempt(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    attempts = []
    retries = []

    def fake_download(
        url,
        *,
        output_dir,
        cookie_source,
        on_progress,
        audio_only=False,
        playlist=False,
        with_thumbnail=False,
        prefer_h264=False,
        video_quality="max",
        subtitles=False,
        subtitle_langs="es,en",
        section_from="",
        section_to="",
        cancel=None,
        on_title=None,
    ):
        attempts.append(1)
        raise DownloadError("sin red")

    monkeypatch.setattr(pipeline.downloader, "download", fake_download)

    with pytest.raises(JobError) as excinfo:
        pipeline.run_job(
            make_request(tmp_path),
            lambda progress: None,
            on_retry_update=lambda: retries.append(1) or False,
        )

    assert "sin red" in str(excinfo.value)
    assert len(retries) == 1
    assert len(attempts) == 1


def test_download_failing_twice_raises_job_error_with_cause(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    install_download(monkeypatch, None, error=DownloadError("sin red"))

    with pytest.raises(JobError) as excinfo:
        pipeline.run_job(
            make_request(tmp_path),
            lambda progress: None,
            on_retry_update=lambda: True,
        )

    assert "sin red" in str(excinfo.value)
    assert "none" in str(excinfo.value)


def test_download_failing_twice_reports_second_cause(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    errors = [DownloadError("primero"), DownloadError("segundo")]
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
        prefer_h264=False,
        video_quality="max",
        subtitles=False,
        subtitle_langs="es,en",
        section_from="",
        section_to="",
        cancel=None,
        on_title=None,
    ):
        attempts.append(1)
        raise errors[len(attempts) - 1]

    monkeypatch.setattr(pipeline.downloader, "download", fake_download)

    with pytest.raises(JobError) as excinfo:
        pipeline.run_job(
            make_request(tmp_path),
            lambda progress: None,
            on_retry_update=lambda: True,
        )

    assert "segundo" in str(excinfo.value)
    assert "primero" not in str(excinfo.value)
    assert excinfo.value.__cause__ is errors[1]
    assert len(attempts) == 2


# 13. Fallo de conversión aborta el resto.
def test_conversion_error_aborts_remaining_items(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    items = [make_item(tmp_path, f"destino/v{i}.mkv") for i in (1, 2, 3)]
    install_download(monkeypatch, items)
    converted = []

    def fake_convert(input_path, *, output_dir, on_progress, encoder=None, cancel=None):
        converted.append(input_path)
        if input_path == items[1].path:
            raise ConversionError("ffmpeg roto")
        output = output_dir / (input_path.stem + ".mp4")
        output.write_bytes(b"x")
        return output

    monkeypatch.setattr(pipeline.converter, "convert", fake_convert)

    with pytest.raises(JobError) as excinfo:
        pipeline.run_job(make_request(tmp_path), lambda progress: None)

    assert "ffmpeg roto" in str(excinfo.value)
    assert converted == [items[0].path, items[1].path]


@pytest.mark.parametrize(
    "album_playlist", [False, True], ids=["mp3-suelto", "album"]
)
def test_mp3_conversion_error_raises_job_error(monkeypatch, tmp_path, album_playlist):
    install_cookies(monkeypatch)
    item = make_item(
        tmp_path, "destino/a.webm", info={"artist": "A", "title": "Uno"}
    )
    install_download(monkeypatch, [item])
    install_convert_to_mp3(monkeypatch, error=ConversionError("ffmpeg roto"))

    with pytest.raises(JobError) as excinfo:
        pipeline.run_job(
            make_request(tmp_path, audio_only=True, album=album_playlist, playlist=album_playlist),
            lambda progress: None,
        )

    assert "conversión fallida: ffmpeg roto" in str(excinfo.value)


# 14. Cancelación.
def test_cancel_before_start_raises_job_error(monkeypatch, tmp_path):
    cancel = threading.Event()
    cancel.set()

    with pytest.raises(JobError) as excinfo:
        pipeline.run_job(
            make_request(tmp_path), lambda progress: None, cancel=cancel
        )

    assert str(excinfo.value) == "cancelado"


def test_cancel_after_first_item_stops_before_second(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    items = [make_item(tmp_path, f"destino/v{i}.mkv") for i in (1, 2, 3)]
    install_download(monkeypatch, items)
    flag = threading.Event()
    converted = []

    def fake_convert(input_path, *, output_dir, on_progress, encoder=None, cancel=None):
        converted.append(input_path)
        if input_path == items[0].path:
            flag.set()
        output = output_dir / (input_path.stem + ".mp4")
        output.write_bytes(b"x")
        return output

    monkeypatch.setattr(pipeline.converter, "convert", fake_convert)

    with pytest.raises(JobError) as excinfo:
        pipeline.run_job(
            make_request(tmp_path), lambda progress: None, cancel=flag
        )

    assert str(excinfo.value) == "cancelado"
    assert converted == [items[0].path]


def test_cancel_is_forwarded_to_download_and_convert(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/v.mkv")
    flag = threading.Event()
    download_calls = install_download(monkeypatch, [item])
    convert_calls = install_convert(monkeypatch)

    pipeline.run_job(make_request(tmp_path), lambda progress: None, cancel=flag)

    assert download_calls[0]["cancel"] is flag
    assert convert_calls[0]["cancel"] is flag


def test_title_callback_is_forwarded_to_download(monkeypatch, tmp_path):
    install_cookies(monkeypatch)
    download_calls = install_download(monkeypatch, [make_item(tmp_path, "destino/v.mkv")])
    install_convert(monkeypatch)
    titles = []

    pipeline.run_job(make_request(tmp_path), lambda progress: None, on_title=titles.append)

    assert download_calls[0]["on_title"] == titles.append


# 15. Velocidad en el progreso: llega en "download" y es 0.0 al convertir,
# tanto en vídeo ("convert") como en MP3 suelto ("mp3").
@pytest.mark.parametrize("audio_only", [False, True], ids=["video", "mp3"])
def test_speed_reaches_download_and_is_zero_in_conversion(
    monkeypatch, tmp_path, audio_only
):
    install_cookies(monkeypatch)
    item = make_item(tmp_path, "destino/v.mkv")
    install_download(
        monkeypatch,
        [item],
        progress=[StageProgress(fraction=0.5, speed=2.0 * 1024 ** 2, eta=3.0)],
    )
    if audio_only:
        install_convert_to_mp3(monkeypatch, progress=[StageProgress(fraction=0.5)])
    else:
        install_convert(monkeypatch, progress=[StageProgress(fraction=0.5)])
    received = []

    pipeline.run_job(
        make_request(tmp_path, audio_only=audio_only), received.append
    )

    download = next(
        entry for entry in received if entry.stage == "download" and entry.speed
    )
    assert download.speed == pytest.approx(2.0 * 1024 ** 2)
    assert all(entry.speed == 0.0 for entry in received if entry.stage != "download")
    expected_stage = "mp3" if audio_only else "convert"
    assert any(entry.stage == expected_stage for entry in received)
