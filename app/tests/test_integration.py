"""Pruebas de integración de extremo a extremo.

Ejercitan el recorrido real ``pipeline.run_job`` → ``downloader.download`` →
``converter.convert``/``convert_to_mp3`` → ``cookies.export_cookies`` sin red,
sin yt-dlp, sin ffmpeg y sin Brave: se monkeypatchea ``proc.run_streaming``
(subproceso) y la extracción de cookies por CDP. El doble de subprocesos imita
lo justo de yt-dlp (escribe las líneas JSON en ``path_file`` y crea los ficheros
de medios y miniaturas), ffprobe (JSON con códecs y duración) y ffmpeg (crea la
salida que indique el último argumento). Los ficheros de trabajo viven en
``tmp_path``.

Las últimas pruebas recorren lo mismo desde la vista: ``webui.run_gui`` con el
``Controller`` real, sin ventana (``webview`` sustituido por ``HeadlessWebview``).
"""

import json
import queue
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from joseante import (
    bandcamp,
    controller,
    config,
    cookies,
    finder,
    music_job,
    pipeline,
    proc,
    release,
    spotify,
    taskbar,
    trackmatch,
    updater,
    web,
    webui,
)
from joseante.config import Config
from joseante.cookies import CookieRecord, CookieSource, write_netscape_cookies
from joseante.downloader import DownloadedItem
from joseante.probe import LinkInfo
from joseante.finder import Sources
from joseante.music_job import (
    REVIEW_DOUBT,
    REVIEW_MISSING,
    MusicRequest,
    ReviewDecision,
)
from joseante.pipeline import JobError, JobRequest
from joseante.progress import StageProgress
from joseante.trackmatch import SOURCE_YOUTUBE, SOURCE_YTMUSIC, AlbumHit, Candidate


class FakeProcesses:
    """Doble de ``proc.run_streaming`` para yt-dlp, ffprobe y ffmpeg.

    ``items`` describe los elementos que ve yt-dlp (una lista de diccionarios
    con los campos de metadata que informa por fichero; la clave ``thumbnail``
    pide crear una miniatura ``.jpg`` hermana). Si la orden trae ``--yes-playlist``
    se procesan todos; si no, solo el primero, igual que yt-dlp con
    ``--no-playlist --playlist-items 1``. ``download_failures`` hace fallar las
    primeras llamadas de yt-dlp.
    """

    def __init__(self, *, items=None, download_failures=0, duration=60.0):
        self.items = list(items) if items is not None else [{"title": "Video"}]
        self.download_failures = download_failures
        self.duration = duration
        self.download_calls = 0
        self.convert_calls = 0
        self.update_calls = 0
        self.download_commands = []
        self.convert_commands = []

    def __call__(self, args, *, on_line=None, cancel=None, timeout=None, cwd=None):
        program = Path(args[0]).name.lower()
        if "-U" in args:
            self.update_calls += 1
            return proc.ProcessResult(0, "yt-dlp actualizado\n", "")
        if program.startswith("yt-"):
            return self._download(args, on_line)
        if program.startswith("ffprobe"):
            return self._probe()
        if program.startswith("ffmpeg"):
            return self._convert(args, on_line)
        raise AssertionError(f"comando inesperado: {args}")

    def _download(self, args, on_line):
        self.download_calls += 1
        self.download_commands.append(list(args))
        if self.download_calls <= self.download_failures:
            return proc.ProcessResult(1, "", "ERROR: fallo simulado de yt-dlp")

        output_dir = Path(args[args.index("-P") + 1])
        output_dir.mkdir(parents=True, exist_ok=True)
        playlist = "--yes-playlist" in args
        with_thumbnail = "--write-thumbnail" in args
        path_file = Path(args[args.index("--print-to-file") + 2])

        chosen = self.items if playlist else self.items[:1]
        lines = []
        for index, metadata in enumerate(chosen):
            media = output_dir / f"item{index}.webm"
            media.write_bytes(b"origen")
            info = dict(metadata)
            wants_thumbnail = bool(info.pop("thumbnail", False))
            if with_thumbnail and wants_thumbnail:
                media.with_suffix(".jpg").write_bytes(b"jpg")
            info["filepath"] = str(media)
            lines.append(json.dumps(info, ensure_ascii=False))
        path_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        if on_line is not None:
            total = len(chosen)
            for index in range(total):
                for percent in (0.0, 50.0, 100.0):
                    if total > 1:
                        on_line(
                            f"download:{percent:5.1f}%|1.00MiB/s|00:00"
                            f"|{index + 1}|{total}"
                        )
                    else:
                        on_line(f"download:{percent:5.1f}%|1.00MiB/s|00:00")
        return proc.ProcessResult(0, "", "")

    def _probe(self):
        payload = {
            "streams": [
                {"codec_type": "video", "codec_name": "vp9"},
                {"codec_type": "audio", "codec_name": "opus", "bit_rate": "128000"},
            ],
            "format": {"duration": str(self.duration), "bit_rate": "128000"},
        }
        return proc.ProcessResult(0, json.dumps(payload), "")

    def _convert(self, args, on_line):
        self.convert_calls += 1
        self.convert_commands.append(list(args))
        output_path = Path(args[-1])
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"convertido")
        if on_line is not None:
            for fraction in (0.0, 0.5, 1.0):
                on_line(f"out_time_ms={int(fraction * self.duration * 1e6)}")
        return proc.ProcessResult(0, "", "")


def install_fake_processes(monkeypatch, **kwargs):
    """Sustituye ``proc.run_streaming`` por el doble y lo devuelve."""
    fake = FakeProcesses(**kwargs)
    monkeypatch.setattr(proc, "run_streaming", fake)
    monkeypatch.setattr(
        pipeline.encoders,
        "cached",
        lambda *args, **options: pipeline.encoders.CANDIDATES[0],
    )
    return fake


def install_no_cookies(monkeypatch):
    """Sin sesión propia: se descarga sin cookies."""


def install_cdp_cookies(monkeypatch, records):
    """Las cookies ya viajan en la petición; no hay nada que instalar."""


def make_request(tmp_path, **overrides):
    """``JobRequest`` con valores válidos y los campos que indique la prueba."""
    params = {
        "url": "https://ejemplo/video",
        "output_dir": tmp_path / "salida",
        "cookie_source": CookieSource("none", ""),
    }
    params.update(overrides)
    return JobRequest(**params)


def sample_records():
    """Cookies de ejemplo como las devolvería CDP."""
    return [
        CookieRecord(
            domain=".youtube.com",
            path="/",
            secure=True,
            expires=0,
            name="SID",
            value="valor",
        )
    ]


def test_video_suelto_descarga_convierte_y_deja_mp4(monkeypatch, tmp_path):
    """Recorrido feliz de un vídeo: descarga → H.264 → un único MP4 final."""
    fake = install_fake_processes(monkeypatch)
    install_no_cookies(monkeypatch)
    request = make_request(tmp_path)
    progress = []

    final = pipeline.run_job(request, progress.append)

    assert final == [request.output_dir / "item0.mp4"]
    assert final[0].is_file()
    assert fake.download_calls == 1
    assert fake.convert_calls == 1

    fractions = [item.fraction for item in progress]
    assert fractions[0] == pytest.approx(0.0)
    assert fractions[-1] == pytest.approx(1.0)
    assert all(a <= b for a, b in zip(fractions, fractions[1:]))
    assert all(0.0 <= value <= 1.0 for value in fractions)
    assert {item.stage for item in progress} == {"download", "convert"}


def test_playlist_sin_casilla_baja_solo_el_primero(monkeypatch, tmp_path):
    """Sin "Descargar playlist", una URL de playlist baja solo el primer elemento."""
    fake = install_fake_processes(
        monkeypatch,
        items=[{"title": "Uno"}, {"title": "Dos"}, {"title": "Tres"}],
    )
    install_no_cookies(monkeypatch)
    request = make_request(tmp_path, playlist=False)

    final = pipeline.run_job(request, lambda progress: None)

    command = fake.download_commands[0]
    assert "--no-playlist" in command
    assert command[command.index("--playlist-items") + 1] == "1"
    assert "--yes-playlist" not in command
    assert final == [request.output_dir / "item0.mp4"]
    assert fake.convert_calls == 1


def test_playlist_de_videos_baja_y_convierte_todos(monkeypatch, tmp_path):
    """Con "Descargar playlist de vídeos" se bajan y convierten todos."""
    fake = install_fake_processes(
        monkeypatch,
        items=[{"title": "Uno"}, {"title": "Dos"}, {"title": "Tres"}],
    )
    install_no_cookies(monkeypatch)
    request = make_request(tmp_path, playlist=True)
    messages = []

    final = pipeline.run_job(
        request, lambda progress: messages.append(progress.message)
    )

    command = fake.download_commands[0]
    assert "--yes-playlist" in command
    assert "--ignore-errors" in command
    assert final == [
        request.output_dir / "item0.mp4",
        request.output_dir / "item1.mp4",
        request.output_dir / "item2.mp4",
    ]
    assert all(path.is_file() for path in final)
    assert fake.convert_calls == 3
    assert "Elemento 1/3" in messages
    assert "Elemento 3/3" in messages


def test_mp3_suelto_baja_audio_convierte_y_borra_intermedio(monkeypatch, tmp_path):
    """Con MP3, un vídeo suelto baja solo audio, queda un MP3 y no el intermedio."""
    fake = install_fake_processes(
        monkeypatch,
        items=[{"title": "Cancion", "abr": 129.5}],
    )
    install_no_cookies(monkeypatch)
    request = make_request(tmp_path, audio_only=True, mp3_bitrate="max")
    stages = []

    final = pipeline.run_job(
        request, lambda progress: stages.append(progress.stage)
    )

    command = fake.download_commands[0]
    assert command[command.index("-f") + 1] == "ba/b"
    assert "--merge-output-format" not in command
    assert final == [request.output_dir / "item0.mp3"]
    assert final[0].is_file()
    assert not (request.output_dir / "item0.webm").exists()
    assert "mp3" in stages


def test_album_baja_playlist_nombra_pistas_y_comparte_portada(monkeypatch, tmp_path):
    """Álbum MP3: nombres NN - Artista - Canción, etiquetas ID3 y portada común."""
    fake = install_fake_processes(
        monkeypatch,
        items=[
            {
                "title": "Primera",
                "artist": "Artista",
                "playlist_title": "Album - Mi Disco",
                "playlist_index": 1,
                "upload_date": "20240102",
                "abr": 129.5,
            },
            {
                "title": "Segunda",
                "artist": "Artista",
                "playlist_title": "Album - Mi Disco",
                "playlist_index": 2,
                "upload_date": "20240102",
                "abr": 129.5,
                "thumbnail": True,
            },
        ],
    )
    install_no_cookies(monkeypatch)
    request = make_request(
        tmp_path, audio_only=True, album=True, playlist=True, mp3_bitrate="128"
    )

    final = pipeline.run_job(request, lambda progress: None)

    album_dir = request.output_dir / "Artista - 2024 - Mi Disco"
    assert final == [
        album_dir / "01 - Artista - Primera.mp3",
        album_dir / "02 - Artista - Segunda.mp3",
    ]
    assert all(path.is_file() for path in final)
    assert fake.download_calls == 1
    assert fake.convert_calls == 2

    # Ambas pistas reciben la misma portada (miniatura del segundo item), su
    # track y las etiquetas ID3.
    cover = str(request.output_dir / "item1.jpg")
    for index, command in enumerate(fake.convert_commands):
        inputs = [
            command[position + 1]
            for position, value in enumerate(command)
            if value == "-i"
        ]
        assert inputs == [str(request.output_dir / f"item{index}.webm"), cover]
        assert f"track={index + 1}/2" in command
        assert "artist=Artista" in command
        assert "album=Mi Disco" in command
        assert "date=2024" in command
    # Al terminar, ni los descargados ni las miniaturas siguen en disco.
    assert not (request.output_dir / "item0.webm").exists()
    assert not (request.output_dir / "item1.webm").exists()
    assert not (request.output_dir / "item1.jpg").exists()


def test_end_to_end_happy_path_con_cookies(monkeypatch, tmp_path):
    """Las cookies de la sesión propia viajan a yt-dlp con --cookies."""
    fake = install_fake_processes(monkeypatch)
    dest = tmp_path / "cookies.txt"
    write_netscape_cookies(sample_records(), dest)
    request = make_request(
        tmp_path, cookie_source=CookieSource("file", str(dest.resolve()))
    )

    final = pipeline.run_job(request, lambda progress: None)

    assert final[0].is_file()
    assert dest.is_file()
    command = fake.download_commands[0]
    assert "--cookies" in command
    assert Path(command[command.index("--cookies") + 1]) == dest.resolve()


def test_cookies_unavailable_downloads_without_error(monkeypatch, tmp_path):
    """Sin Brave accesible se descarga sin cookies y sin error."""
    fake = install_fake_processes(monkeypatch)
    install_no_cookies(monkeypatch)
    request = make_request(tmp_path)

    final = pipeline.run_job(request, lambda progress: None)

    assert final[0].is_file()
    assert "--cookies" not in fake.download_commands[0]


def test_without_cookie_source_downloads_without_cookies(monkeypatch, tmp_path):
    """Sin sesión ni Firefox, la descarga sigue sin cookies."""
    fake = install_fake_processes(monkeypatch)
    request = make_request(tmp_path)

    final = pipeline.run_job(request, lambda progress: None)

    assert final[0].is_file()
    assert "--cookies" not in fake.download_commands[0]
    assert "--cookies-from-browser" not in fake.download_commands[0]


def test_download_failure_updates_ytdlp_and_retries(monkeypatch, tmp_path):
    """Un fallo de descarga actualiza yt-dlp y reintenta una vez."""
    fake = install_fake_processes(monkeypatch, download_failures=1)
    install_no_cookies(monkeypatch)
    config_path = tmp_path / "config.ini"
    app_config = config.load_config(config_path)
    retries = []

    def retry_update():
        result = updater.force_update(app_config, config_path)
        retries.append(result.updated)
        return result.updated

    final = pipeline.run_job(
        make_request(tmp_path),
        lambda progress: None,
        on_retry_update=retry_update,
    )

    assert final[0].is_file()
    assert fake.download_calls == 2
    assert fake.update_calls == 1
    assert retries == [True]
    assert app_config.last_update != ""


def test_download_failure_without_update_raises_job_error(monkeypatch, tmp_path):
    """Si el reintento también falla, el trabajo termina en JobError."""
    fake = install_fake_processes(monkeypatch, download_failures=2)
    install_no_cookies(monkeypatch)

    with pytest.raises(JobError) as excinfo:
        pipeline.run_job(
            make_request(tmp_path),
            lambda progress: None,
            on_retry_update=lambda: True,
        )

    assert "fallo simulado" in str(excinfo.value)
    assert fake.download_calls == 2


def test_mp3_con_colision_de_nombre_usa_sufijo(monkeypatch, tmp_path):
    """Si ya existe el MP3 de destino, la salida se guarda como «(1).mp3»."""
    install_fake_processes(monkeypatch, items=[{"title": "Cancion", "abr": 128}])
    install_no_cookies(monkeypatch)
    request = make_request(tmp_path, audio_only=True)
    request.output_dir.mkdir()
    (request.output_dir / "item0.mp3").write_bytes(b"ocupado")

    final = pipeline.run_job(request, lambda progress: None)

    assert final == [request.output_dir / "item0 (1).mp3"]
    assert final[0].is_file()


def test_absent_config_creates_documented_defaults(tmp_path):
    """Un config.ini ausente se crea con los defaults documentados."""
    config_path = tmp_path / "config.ini"

    loaded = config.load_config(config_path)

    assert config_path.is_file()
    defaults = config.default_config()
    assert loaded.output_dir == defaults.output_dir
    assert loaded.output_dir.name == config.OUTPUT_DIR_NAME
    assert loaded.cookies_file == defaults.cookies_file
    assert loaded.tab == "video"
    assert loaded.video_quality == "max"
    assert loaded.subtitles is False
    assert loaded.subtitle_langs == "es,en"
    assert loaded.audio_format == "mp3"
    assert loaded.mp3_bitrate == "max"
    assert loaded.close_when_done is False
    assert loaded.play_sound_when_done is False
    assert loaded.last_update == ""


def test_corrupt_config_raises_explicit_error(tmp_path):
    """Un config.ini corrupto no cae en silencio: ConfigError con la ruta."""
    config_path = tmp_path / "config.ini"
    config_path.write_text("{no json", encoding="utf-8")

    with pytest.raises(config.ConfigError) as excinfo:
        config.load_config(config_path)

    assert str(config_path) in str(excinfo.value)


# --- Integración musical: fixtures reales de Spotify/Bandcamp con music_job ---

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(name: str) -> str:
    """Contenido de un fixture de ``tests/fixtures``."""
    return (FIXTURES / name).read_text(encoding="utf-8")


def install_fixture_pages(monkeypatch, *, bandcamp_page=None, spotify_page=None):
    """Sustituye los lectores HTTP de página por fixtures (sin red)."""
    if bandcamp_page is not None:
        monkeypatch.setattr(web, "fetch_text_curl", lambda url: bandcamp_page)
    if spotify_page is not None:
        monkeypatch.setattr(web, "fetch_text", lambda url: spotify_page)


def install_file_downloads(monkeypatch):
    """Sustituye ``web.fetch_to_file``; crea el destino y registra las llamadas."""
    calls = []

    def fake_fetch(url, dest, *, on_progress=None, cancel=None, timeout=None):
        dest = Path(dest)
        calls.append({"url": url, "dest": dest})
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"datos")
        if on_progress is not None:
            on_progress(len(b"datos"), len(b"datos"))
        return dest

    monkeypatch.setattr(web, "fetch_to_file", fake_fetch)
    return calls


def install_cover_preview(monkeypatch):
    """Sustituye ``converter.make_cover_preview``; crea el PNG pedido."""
    calls = []

    def fake_preview(cover, dest_png, **kwargs):
        dest_png = Path(dest_png)
        calls.append(dest_png)
        dest_png.parent.mkdir(parents=True, exist_ok=True)
        dest_png.write_bytes(b"png")
        return dest_png

    monkeypatch.setattr(music_job.converter, "make_cover_preview", fake_preview)
    return calls


class FinderDoubles:
    """``finder.Sources`` con dobles que registran cada consulta (sin red)."""

    def __init__(self, **responses):
        self.calls = []
        self._responses = responses

    def _respond(self, kind, argument):
        self.calls.append((kind, argument))
        value = self._responses.get(kind, [])
        if isinstance(value, BaseException):
            raise value
        if callable(value):
            return value(argument)
        return list(value)

    def build(self):
        """``Sources`` que delegan en este registrador."""
        return Sources(
            search_albums=lambda q: self._respond("search_albums", q),
            album_tracks=lambda browse_id: self._respond("album_tracks", browse_id),
            search_songs=lambda q: self._respond("search_songs", q),
            search_youtube=lambda q: self._respond("search_youtube", q),
            search_soundcloud=lambda q: self._respond("search_soundcloud", q),
            search_bandcamp=lambda q: self._respond("search_bandcamp", q),
        )

    def queries(self, kind):
        """Argumentos con los que se llamó a la función `kind`."""
        return [argument for name, argument in self.calls if name == kind]


def install_finder(monkeypatch, doubles):
    """Sustituye ``finder.default_sources`` por los dobles dados."""
    sources = doubles.build()
    monkeypatch.setattr(finder, "default_sources", lambda cancel=None: sources)
    return doubles


def sure_for(track, *, artist, source=SOURCE_YTMUSIC, duration=None, url=None):
    """Candidato que ``trackmatch`` clasifica como seguro para `track`."""
    return Candidate(
        source=source,
        url=url if url is not None else f"https://{source}/{track.number}",
        title=track.title,
        artist=artist,
        duration=track.duration if duration is None else duration,
    )


def songs_by_query(tracks, *, artist):
    """Doble de ``search_songs`` que da un candidato seguro por consulta."""
    mapping = {}
    for track in tracks:
        if track.stream_url:
            continue
        used = track.artist or artist
        mapping[trackmatch.build_query(used, track.title)] = [
            sure_for(track, artist=used)
        ]
    return lambda query: mapping.get(query, [])


def install_audio_download(monkeypatch, *, abr=160):
    """Sustituye ``downloader.download``; crea un audio y devuelve un item."""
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
        on_error_retry=None,
        cancel=None,
        yt_dlp="yt-dlp",
    ):
        calls.append({"url": url, "cookie_source": cookie_source})
        path = Path(output_dir) / f"audio{len(calls)}.webm"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"audio")
        on_progress(StageProgress(fraction=1.0))
        return [DownloadedItem(path=path, info={"abr": abr})]

    monkeypatch.setattr(music_job.downloader, "download", fake_download)
    return calls


def install_mp3_conversion(monkeypatch):
    """Sustituye ``converter.convert_to_mp3``; crea el MP3 y registra sus tags."""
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
        output_path = Path(output_path)
        calls.append({"tags": tags, "output_path": output_path, "bitrate": bitrate})
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"mp3")
        on_progress(StageProgress(fraction=1.0))
        return output_path

    monkeypatch.setattr(music_job.converter, "convert_to_mp3", fake_convert_to_mp3)
    return calls


def install_mp3_tagging(monkeypatch):
    """Sustituye ``converter.tag_mp3``; copia sin recodificar y registra sus tags."""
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
        output_path = Path(output_path)
        calls.append({"tags": tags, "output_path": output_path})
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"mp3")
        if on_progress is not None:
            on_progress(StageProgress(fraction=1.0))
        return output_path

    monkeypatch.setattr(music_job.converter, "tag_mp3", fake_tag_mp3)
    return calls


def install_music_cookies(monkeypatch):
    """Las cookies ya viajan en la petición; no hay nada que instalar."""
    return []


def make_music_request(tmp_path, **overrides):
    """``MusicRequest`` con valores válidos y los campos que indique la prueba."""
    params = {
        "url": "https://artista.bandcamp.com/album/disco",
        "output_dir": tmp_path / "destino",
        "cookie_source": CookieSource("none", ""),
    }
    params.update(overrides)
    return MusicRequest(**params)


def test_bandcamp_album_fixture_mezcla_escucha_y_youtube(monkeypatch, tmp_path):
    """Fixture de álbum: escucha abierta por tag_mp3 y el resto por YouTube.

    Todas las pistas quedan en ``Artista - Año - Álbum`` con nombre
    ``NN - Artista - Canción.mp3`` y con el artista confirmado en el diálogo.
    """
    install_fixture_pages(monkeypatch, bandcamp_page=_fixture("bandcamp_album.html"))
    fetched = bandcamp.fetch_release(
        "https://bonobomusic.bandcamp.com/album/black-sands-remixed"
    )
    http_calls = install_file_downloads(monkeypatch)
    install_cover_preview(monkeypatch)
    doubles = install_finder(
        monkeypatch,
        FinderDoubles(
            search_songs=songs_by_query(fetched.tracks, artist="Artista Confirmado")
        ),
    )
    download_calls = install_audio_download(monkeypatch)
    convert_calls = install_mp3_conversion(monkeypatch)
    tag_calls = install_mp3_tagging(monkeypatch)
    install_music_cookies(monkeypatch)
    notices = []
    choice = release.ReleaseChoice("Artista Confirmado", "Black Sands Remixed", "2012")
    request = make_music_request(
        tmp_path, url="https://bonobomusic.bandcamp.com/album/black-sands-remixed"
    )

    result = music_job.run_music_job(
        request,
        lambda progress: None,
        on_confirm=lambda proposal: choice,
        on_notice=notices.append,
    )

    album_dir = tmp_path / "destino" / "Artista Confirmado - 2012 - Black Sands Remixed"
    assert len(result) == 15
    assert all(path.parent == album_dir for path in result)
    for index, path in enumerate(result, start=1):
        assert path.name.startswith(f"{index:02d} - Artista Confirmado - ")
        assert path.suffix == ".mp3"

    # La única pista con escucha abierta del fixture (la 10) va por tag_mp3.
    stream_dests = [
        call["dest"] for call in http_calls if call["url"].startswith("https://t4.bcbits")
    ]
    assert len(stream_dests) == 1
    assert stream_dests[0].name == "010.mp3"
    assert stream_dests[0].parent.name.startswith(".joseante-")
    assert len(tag_calls) == 1
    assert tag_calls[0]["output_path"] == result[9]
    assert tag_calls[0]["tags"].artist == choice.artist

    # Las otras 14 se completan buscando en las fuentes, todas con el artista confirmado.
    assert len(convert_calls) == 14
    assert len(doubles.queries("search_songs")) == 14
    assert len(download_calls) == 14
    assert all(call["tags"].artist == choice.artist for call in tag_calls + convert_calls)
    assert any("← YouTube Music" in text for text in notices)


def test_spotify_album_fixture_confirma_artista_en_todas(monkeypatch, tmp_path):
    """Fixture embed de Spotify: el artista confirmado se escribe en todas."""
    install_fixture_pages(monkeypatch, spotify_page=_fixture("spotify_embed_album.html"))
    fetched = spotify.fetch_release(
        "https://open.spotify.com/album/4aawyAB9vmqN3uQ7FjRGTy"
    )
    install_file_downloads(monkeypatch)
    install_cover_preview(monkeypatch)
    doubles = install_finder(
        monkeypatch,
        FinderDoubles(
            search_songs=songs_by_query(fetched.tracks, artist="Artista Nuevo")
        ),
    )
    install_audio_download(monkeypatch)
    convert_calls = install_mp3_conversion(monkeypatch)
    install_mp3_tagging(monkeypatch)
    install_music_cookies(monkeypatch)
    seen = []

    def on_confirm(proposal):
        seen.append(proposal)
        return release.ReleaseChoice("Artista Nuevo", "Global Warming", "2012")

    request = make_music_request(
        tmp_path, url="https://open.spotify.com/album/4aawyAB9vmqN3uQ7FjRGTy"
    )
    result = music_job.run_music_job(request, lambda progress: None, on_confirm=on_confirm)

    assert len(seen) == 1
    assert seen[0].choice.artist == "Pitbull"
    assert seen[0].release.service == "spotify"
    album_dir = tmp_path / "destino" / "Artista Nuevo - 2012 - Global Warming"
    assert len(result) == 18
    assert all(path.parent == album_dir for path in result)
    assert len(convert_calls) == 18
    assert len(doubles.queries("search_songs")) == 18
    assert all(call["tags"].artist == "Artista Nuevo" for call in convert_calls)
    assert all(call["tags"].album == "Global Warming" for call in convert_calls)
    assert all(call["tags"].artist != "Pitbull" for call in convert_calls)


def test_spotify_album_doubt_and_missing_track_review(monkeypatch, tmp_path):
    """Álbum de Spotify: 2 seguras del álbum de YouTube Music, 1 dudosa y 1 sin
    encontrar; la revisión elige la dudosa y salta la otra → 3 MP3 etiquetados
    con el artista común."""
    entity = spotify.parse_embed_entity(_fixture("spotify_embed_album.html"))
    full = spotify.release_from_entities(
        "https://open.spotify.com/album/4aawyAB9vmqN3uQ7FjRGTy", entity, None
    )
    album = replace(full, year="2012", tracks=full.tracks[:4])
    monkeypatch.setattr(music_job.spotify, "fetch_release", lambda url: album)

    install_file_downloads(monkeypatch)
    install_cover_preview(monkeypatch)
    download_calls = install_audio_download(monkeypatch)
    convert_calls = install_mp3_conversion(monkeypatch)
    install_mp3_tagging(monkeypatch)
    install_music_cookies(monkeypatch)

    tracks = album.tracks
    hit = AlbumHit("album-1", album.title, album.artist, album.year)
    album_candidates = [
        sure_for(tracks[0], artist=tracks[0].artist),
        sure_for(tracks[1], artist=tracks[1].artist),
    ]
    doubt_artist = tracks[2].artist or album.artist
    doubt_candidate = Candidate(
        source=SOURCE_YOUTUBE,
        url="https://youtube/doubt",
        title=tracks[2].title,
        artist=doubt_artist,
        duration=tracks[2].duration + 5.0,
    )
    songs = {trackmatch.build_query(doubt_artist, tracks[2].title): [doubt_candidate]}
    doubles = install_finder(
        monkeypatch,
        FinderDoubles(
            search_albums=[hit],
            album_tracks=album_candidates,
            search_songs=lambda query: songs.get(query, []),
        ),
    )
    seen = []

    def on_review(items):
        seen.append(items)
        return [
            ReviewDecision(items[0].index, items[0].matches[0].candidate),
            ReviewDecision(items[1].index, None),
        ]

    choice = release.ReleaseChoice(album.artist, album.title, album.year)
    request = make_music_request(
        tmp_path, url="https://open.spotify.com/album/4aawyAB9vmqN3uQ7FjRGTy"
    )
    result = music_job.run_music_job(
        request,
        lambda progress: None,
        on_confirm=lambda proposal: choice,
        on_review=on_review,
    )

    album_dir = tmp_path / "destino" / f"{album.artist} - 2012 - {album.title}"
    assert len(seen) == 1
    assert [item.reason for item in seen[0]] == [REVIEW_DOUBT, REVIEW_MISSING]
    assert [item.index for item in seen[0]] == [3, 4]
    assert len(result) == 3
    assert all(path.parent == album_dir for path in result)
    assert [path.suffix for path in result] == [".mp3", ".mp3", ".mp3"]
    assert [path.name[:2] for path in result] == ["01", "02", "03"]
    assert all(call["tags"].artist == album.artist for call in convert_calls)
    # El álbum de YouTube Music resolvió las dos primeras; las otras dos, no.
    assert len(doubles.queries("search_albums")) == 1
    assert len(doubles.queries("album_tracks")) == 1
    assert len(doubles.queries("search_songs")) == 2
    assert [call["url"] for call in download_calls] == [
        "https://ytmusic/1",
        "https://ytmusic/2",
        "https://youtube/doubt",
    ]


WAIT_SECONDS = 10.0
POLL_SECONDS = 0.01
FAKE_HWND = 4321
APPLY_PREFIX = "window.joseante.apply("
APPLY_SUFFIX = ")"
SPOTIFY_ALBUM_URL = "https://open.spotify.com/album/4aawyAB9vmqN3uQ7FjRGTy"
BANDCAMP_ALBUM_URL = "https://artista.bandcamp.com/album/disco"
YOUTUBE_URL = "https://youtu.be/xyz"


class FakeComTaskbar:
    """Doble del objeto COM: registra lo que `TaskbarProgress` le pide."""

    def __init__(self):
        self.calls = []

    def SetProgressState(self, hwnd, flag):
        self.calls.append(("state", hwnd, flag))

    def SetProgressValue(self, hwnd, completed, total):
        self.calls.append(("value", hwnd, completed, total))


class HeadlessWebview:
    """Sustituye al módulo ``webview``: hace de ventana y de vista.

    ``evaluate_js`` guarda los eventos que recibiría ``app.js``; ``start`` ejecuta
    ``scenario`` en lugar del bucle de la ventana y luego la cierra como el usuario.
    """

    FileDialog = SimpleNamespace(FOLDER=20, OPEN=10)

    def __init__(self, scenario):
        self._scenario = scenario
        self._lock = threading.Lock()
        self._events = []
        self._closing = []
        self.events = SimpleNamespace(closing=self)
        self.native = SimpleNamespace(Handle=SimpleNamespace(ToInt64=lambda: FAKE_HWND))
        self.api = None
        self.delivery_threads = set()
        self.destroyed = threading.Event()

    def __iadd__(self, handler):
        self._closing.append(handler)
        return self

    def create_window(self, _title, **kwargs):
        self.api = kwargs["js_api"]
        return self

    def start(self, **_kwargs):
        self._scenario(self)
        for handler in self._closing:
            handler()

    def evaluate_js(self, script):
        assert script.startswith(APPLY_PREFIX) and script.endswith(APPLY_SUFFIX)
        batch = json.loads(script[len(APPLY_PREFIX) : -len(APPLY_SUFFIX)])
        with self._lock:
            self._events.extend(batch)
            self.delivery_threads.add(threading.get_ident())

    def destroy(self):
        self.destroyed.set()

    def received(self, kind=None):
        """Eventos entregados a la vista hasta ahora, opcionalmente de un tipo."""
        with self._lock:
            return [e for e in self._events if kind is None or e["type"] == kind]

    def wait_for(self, kind, matches=lambda event: True):
        """Espera un evento entregado que cumpla ``matches`` y lo devuelve."""
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline:
            found = [e for e in self.received(kind) if matches(e)]
            if found:
                return found[-1]
            time.sleep(POLL_SECONDS)
        seen = [e["type"] for e in self.received()]
        raise AssertionError(f"la vista no recibió «{kind}»; recibió {seen}")

    def wait_for_state(self, state):
        return self.wait_for("state", lambda event: event["state"] == state)


def run_window(monkeypatch, tmp_path, scenario, *, initial_url="", urls=None, **options):
    """Ejecuta ``webui.run_gui`` sin ventana; devuelve la vista, el INI y la barra."""
    host = HeadlessWebview(scenario)
    com = FakeComTaskbar()
    monkeypatch.setattr(webui, "webview", host)
    monkeypatch.setattr(webui, "webview2_installed", lambda: True)
    monkeypatch.setattr(webui.tools, "ensure_tools", lambda folder, log: True)
    monkeypatch.setattr(taskbar, "_create_taskbar", lambda: com)
    monkeypatch.setattr(
        controller.probe,
        "probe",
        lambda url, **kwargs: LinkInfo("YouTube", "", 1, False, "playlist", False),
    )
    ini = tmp_path / "config.ini"
    app_config = Config(
        output_dir=tmp_path / "destino", first_run_done=True, **options
    )

    assert webui.run_gui(initial_url, app_config, ini, urls) == 0
    return SimpleNamespace(view=host, ini=ini, taskbar=com)


def spotify_album_with_review(monkeypatch):
    """Dobles de un álbum de 4 pistas: 2 seguras, 1 dudosa y 1 sin encontrar."""
    entity = spotify.parse_embed_entity(_fixture("spotify_embed_album.html"))
    full = spotify.release_from_entities(SPOTIFY_ALBUM_URL, entity, None)
    album = replace(full, year="2012", tracks=full.tracks[:4])
    monkeypatch.setattr(music_job.spotify, "fetch_release", lambda url: album)
    install_file_downloads(monkeypatch)
    install_cover_preview(monkeypatch)
    install_audio_download(monkeypatch)
    install_mp3_conversion(monkeypatch)
    install_mp3_tagging(monkeypatch)
    install_music_cookies(monkeypatch)
    tracks = album.tracks
    doubt_artist = tracks[2].artist or album.artist
    doubt = Candidate(
        source=SOURCE_YOUTUBE,
        url="https://youtube/doubt",
        title=tracks[2].title,
        artist=doubt_artist,
        duration=tracks[2].duration + 5.0,
    )
    songs = {trackmatch.build_query(doubt_artist, tracks[2].title): [doubt]}
    install_finder(
        monkeypatch,
        FinderDoubles(
            search_albums=[AlbumHit("album-1", album.title, album.artist, album.year)],
            album_tracks=[
                sure_for(tracks[0], artist=tracks[0].artist),
                sure_for(tracks[1], artist=tracks[1].artist),
            ],
            search_songs=lambda query: songs.get(query, []),
        ),
    )
    return album


def test_video_de_punta_a_punta_por_controller_y_webui(monkeypatch, tmp_path):
    """URL de arranque → vídeo real por pipeline con dobles → eventos en la vista."""
    fake = install_fake_processes(monkeypatch)
    install_no_cookies(monkeypatch)
    before_ready = []

    def scenario(view):
        time.sleep(3 * webui.UI_FLUSH_MS / 1000)
        before_ready.extend(view.received())
        snapshot = view.api.ready()
        assert snapshot["state"]["state"] == "idle"
        view.wait_for_state("finished")

    result = run_window(monkeypatch, tmp_path, scenario, initial_url=YOUTUBE_URL)
    view = result.view

    assert before_ready == []
    assert fake.download_calls == 1 and fake.convert_calls == 1
    assert (tmp_path / "destino" / "item0.mp4").is_file()

    assert view.wait_for("job")["kind"] == "video"
    # El avance se agrupa: de lo muy seguido solo llega el último.
    assert view.received("progress")[-1]["stage"] == "convert"
    summary = view.wait_for("summary")
    assert (summary["kind"], summary["done"], summary["text"]) == ("video", 1, "terminado")
    assert summary["folder"] == str(tmp_path / "destino")
    assert len(view.delivery_threads) == 1

    assert ("value", FAKE_HWND, 1000, 1000) in result.taskbar.calls
    assert result.ini.is_file()


def test_musica_de_punta_a_punta_con_dialogos_por_la_api(monkeypatch, tmp_path):
    """Spotify: submit → confirmar álbum → revisar pistas → MP3 con su resumen."""
    album = spotify_album_with_review(monkeypatch)

    def scenario(view):
        view.api.ready()
        assert "error" not in view.api.submit(SPOTIFY_ALBUM_URL)

        album_dialog = view.wait_for("dialog", lambda e: e["kind"] == "album")
        answer = {"artist": album.artist, "album": album.title, "year": album.year}
        assert "error" not in view.api.answer(album_dialog["id"], answer)

        review = view.wait_for("dialog", lambda e: e["kind"] == "review")
        doubt, missing = review["data"]["items"]
        decisions = [
            {"index": doubt["index"], "candidate": 0, "link": "", "skip": False},
            {"index": missing["index"], "candidate": None, "link": "", "skip": True},
        ]
        assert "error" not in view.api.answer(review["id"], decisions)
        view.wait_for_state("finished")

    result = run_window(monkeypatch, tmp_path, scenario)
    view = result.view

    album_dir = tmp_path / "destino" / f"{album.artist} - 2012 - {album.title}"
    assert sorted(path.name[:2] for path in album_dir.iterdir()) == ["01", "02", "03"]

    assert view.wait_for("job")["kind"] == "music"
    assert {event["id"] for event in view.received("dialog_close")} == {
        event["id"] for event in view.received("dialog")
    }
    summary = view.wait_for("summary")
    assert (summary["done"], summary["total"]) == (3, 4)
    assert [row["phase"] for row in summary["failed"]] == ["saltada"]
    assert summary["folder"] == str(album_dir)

    # Cuántos `track` llegan depende del reloj de entrega; su forma, no.
    assert view.received("track")
    assert all("index" in event and "phase" in event for event in view.received("track"))
    assert len(view.delivery_threads) == 1
    assert not any("Soulseek:" in event["text"] for event in view.received("log"))
    assert ("state", FAKE_HWND, taskbar.TBPF_PAUSED) in result.taskbar.calls


def test_cerrar_la_ventana_con_dialogo_abierto_cancela_y_no_cuelga(monkeypatch, tmp_path):
    """Cierre con un trabajo esperando respuesta: libera el diálogo y termina el hilo."""
    spotify_album_with_review(monkeypatch)

    def scenario(view):
        view.api.ready()
        view.api.submit(SPOTIFY_ALBUM_URL)
        view.wait_for("dialog", lambda e: e["kind"] == "album")

    result = run_window(monkeypatch, tmp_path, scenario)

    assert result.ini.is_file()
    assert list(tmp_path.rglob("*.mp3")) == []


def test_cerrar_al_terminar_cierra_la_ventana_de_verdad(monkeypatch, tmp_path):
    """``close_when_done``: el evento ``close`` llega a ``window.destroy``, no a la vista."""
    install_fake_processes(monkeypatch)
    install_no_cookies(monkeypatch)

    def scenario(view):
        view.api.ready()
        assert view.destroyed.wait(WAIT_SECONDS)

    result = run_window(
        monkeypatch, tmp_path, scenario, initial_url=YOUTUBE_URL, close_when_done=True
    )

    assert result.view.destroyed.is_set()
    assert result.view.received("close") == []


def job_doubles(monkeypatch, tmp_path):
    """Sustituye ``music_job`` y ``pipeline`` enteros; devuelve lo que se pidió a cada uno."""
    started = SimpleNamespace(music=[], video=[], release=threading.Event())
    started.release.set()

    def fake_music(request, on_progress, **_kwargs):
        started.music.append(request.url)
        assert started.release.wait(WAIT_SECONDS)
        return [tmp_path / "destino" / "pista.mp3"]

    def fake_video(request, on_progress, **_kwargs):
        started.video.append(request.url)
        assert started.release.wait(WAIT_SECONDS)
        return [tmp_path / "destino" / "video.mp4"]

    monkeypatch.setattr(music_job, "run_music_job", fake_music)
    monkeypatch.setattr(pipeline, "run_job", fake_video)
    return started


@pytest.mark.parametrize(
    ("url", "tab", "kind"),
    [
        (SPOTIFY_ALBUM_URL, "audio", "music"),
        (BANDCAMP_ALBUM_URL, "audio", "music"),
        (YOUTUBE_URL, "video", "video"),
    ],
)
def test_url_de_otro_lanzamiento_va_a_su_pestana_y_su_trabajo(
    monkeypatch, tmp_path, url, tab, kind
):
    """Instancia única: una URL de la cola se enruta por servicio y arranca sola."""
    started = job_doubles(monkeypatch, tmp_path)
    urls = queue.Queue()
    urls.put(url)

    def scenario(view):
        view.api.ready()
        view.wait_for_state("finished")

    result = run_window(monkeypatch, tmp_path, scenario, urls=urls)

    assert (started.music if kind == "music" else started.video) == [url]
    assert result.view.wait_for("job")["kind"] == kind
    assert result.view.wait_for("state", lambda e: e["tab"] == tab)


def test_url_que_llega_durante_un_trabajo_espera_en_la_cola(monkeypatch, tmp_path):
    """Con un trabajo en marcha la URL se encola; al terminar arranca la siguiente."""
    started = job_doubles(monkeypatch, tmp_path)
    started.release.clear()
    urls = queue.Queue()

    def scenario(view):
        view.api.ready()
        view.api.submit(YOUTUBE_URL)
        view.wait_for_state("running")
        urls.put(SPOTIFY_ALBUM_URL)
        waiting = view.wait_for("state", lambda e: e["queue"])
        assert [item["url"] for item in waiting["queue"]] == [SPOTIFY_ALBUM_URL]
        assert started.music == []
        started.release.set()
        deadline = time.monotonic() + WAIT_SECONDS
        while not started.music and time.monotonic() < deadline:
            time.sleep(POLL_SECONDS)
        view.wait_for("state", lambda e: e["state"] == "finished" and e["queue"] == [])

    run_window(monkeypatch, tmp_path, scenario, urls=urls)

    assert started.video == [YOUTUBE_URL]
    assert started.music == [SPOTIFY_ALBUM_URL]
