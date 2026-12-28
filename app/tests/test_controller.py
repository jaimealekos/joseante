"""Pruebas de controller: la lógica de la ventana, sin webview, sin tkinter y sin red."""

import base64
import inspect
import json
import threading
import time
from pathlib import Path

import pytest

from joseante import controller as controller_module
from joseante import converter, encoders, finder, music_job, pipeline, soulseek, updater
from joseante.config import Config, load_config
from joseante.cookies import CookieRecord, CookieSource
from joseante.probe import LinkInfo
from joseante.controller import Controller
from joseante.jobevents import (
    PHASE_CANCELLED,
    PHASE_CONNECTING,
    PHASE_DONE,
    PHASE_DOWNLOADING,
    PHASE_FAILED,
    PHASE_FOUND,
    PHASE_PENDING,
    PHASE_SEARCHING,
    PHASE_SKIPPED,
    SOURCE_TRYING,
    SourceUpdate,
    TrackUpdate,
)
from joseante.release import Release, ReleaseChoice, ReleaseTrack
from joseante.trackmatch import Candidate, Match

WAIT_SECONDS = 5.0
POLL_SECONDS = 0.005
SPOTIFY_URL = "https://open.spotify.com/album/abc"
SPOTIFY_URL_2 = "https://open.spotify.com/album/def"
YOUTUBE_URL = "https://www.youtube.com/watch?v=abc"
BANDCAMP_URL = "https://artista.bandcamp.com/album/uno"
PASSWORD = "clave-secreta-123"
REAL_RUN_MUSIC_JOB = music_job.run_music_job
REAL_RUN_JOB = pipeline.run_job


def wait_until(predicate, message="la condición no llegó a cumplirse"):
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(POLL_SECONDS)
    pytest.fail(message)


class FakeDialogs:
    def __init__(self):
        self.folder_value = None
        self.image_value = None
        self.clipboard = ""
        self.copied = []
        self.cookie_records = []
        self.cookie_urls = []
        self.logins = []
        self.logouts = []
        self.on_closed = None
        self.notifications = []
        self.foreground = False

    def cookies(self, urls):
        self.cookie_urls = list(urls)
        return list(self.cookie_records)

    def notify(self, title, text):
        self.notifications.append((title, text))

    def active(self):
        return self.foreground

    def login(self, site_url, title, on_closed):
        self.logins.append((site_url, title))
        self.on_closed = on_closed

    def logout(self, urls):
        self.logouts.append(list(urls))

    def folder(self):
        return self.folder_value

    def image(self):
        return self.image_value

    def clipboard_get(self):
        return self.clipboard

    def clipboard_set(self, text):
        self.copied.append(text)


class FakeTaskbar:
    def __init__(self):
        self.calls = []

    def set_state(self, state):
        self.calls.append(("state", state))

    def set_paused(self):
        self.calls.append(("paused",))

    def set_value(self, fraction):
        self.calls.append(("value", fraction))


class FakePlayer:
    def __init__(self, available=True):
        self.is_available = available
        self.current = ""
        self.plays = []
        self.stops = 0

    def available(self):
        return self.is_available

    def play(self, token, url, *, direct):
        self.current = token
        self.plays.append((token, url, direct))

    def stop(self):
        self.current = ""
        self.stops += 1


class JobCall:
    """Un trabajo lanzado: se queda en marcha hasta `finish` o la cancelación."""

    def __init__(self, request, on_progress, kwargs):
        self.request = request
        self.on_progress = on_progress
        self.kwargs = kwargs
        self.release = threading.Event()
        self.result = None
        self.error = None

    def finish(self, result=None, error=None):
        self.result = result
        self.error = error
        self.release.set()


class FakeJobs:
    """Sustituye a los dos trabajos reales, con la firma comprobada contra ellos."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.calls = []
        self.script = None

    def _run(self, real, request, on_progress, kwargs):
        inspect.signature(real).bind(request, on_progress, **kwargs)
        call = JobCall(request, on_progress, kwargs)
        self.calls.append(call)
        if self.script is not None:
            return self.script(call)
        cancel = kwargs["cancel"]
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline:
            if call.release.wait(POLL_SECONDS):
                if call.error is not None:
                    raise call.error
                return call.result if call.result is not None else [self.default_file()]
            if cancel.is_set():
                raise pipeline.JobError("cancelado")
        raise AssertionError("el trabajo de prueba no recibió la orden de terminar")

    def music(self, request, on_progress, **kwargs):
        return self._run(REAL_RUN_MUSIC_JOB, request, on_progress, kwargs)

    def video(self, request, on_progress, **kwargs):
        return self._run(REAL_RUN_JOB, request, on_progress, kwargs)

    def default_file(self):
        path = self.tmp_path / "out" / "uno.mp3"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        return path


class Harness:
    def __init__(self, tmp_path, jobs, available=True, tools_ready=None, **config_fields):
        self.config_path = tmp_path / "config.ini"
        fields = {"first_run_done": True, **config_fields}
        self.config = Config(
            output_dir=tmp_path / "out",
            cookies_file=tmp_path / "cookies.txt",
            **fields,
        )
        self.events = []
        self.dialogs = FakeDialogs()
        self.taskbar = FakeTaskbar()
        self.player = FakePlayer(available)
        self.jobs = jobs
        self.now = 100.0
        self.controller = Controller(
            self.config,
            self.config_path,
            self.events.append,
            self.dialogs,
            self.taskbar,
            self.player,
            clock=lambda: self.now,
            tools_ready=tools_ready,
        )

    def of_type(self, kind):
        return [event for event in list(self.events) if event["type"] == kind]

    def logs(self):
        return self.of_type("log")

    def log_texts(self):
        return [event["text"] for event in self.logs()]

    def last_state(self):
        return self.of_type("state")[-1]

    def wait_state(self, state):
        wait_until(
            lambda: any(e["state"] == state for e in self.of_type("state")),
            f"el estado {state} no llegó",
        )

    def wait_call(self, count=1):
        wait_until(lambda: len(self.jobs.calls) >= count, "el trabajo no arrancó")
        return self.jobs.calls[count - 1]

    def wait_dialog(self, kind):
        wait_until(lambda: self.of_type("dialog"), f"el diálogo {kind} no se abrió")
        dialog = self.of_type("dialog")[-1]
        assert dialog["kind"] == kind
        return dialog

    def run_dialog(self, callback, *args):
        """Llama a un callback de diálogo en un hilo, como el trabajo."""
        result = {}

        def work():
            result["value"] = callback(*args)

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        return thread, result


def single_link(url="https://www.youtube.com/watch?v=abc"):
    """Sondeo por defecto: un solo vídeo, sin lista."""
    return LinkInfo("YouTube", "Vídeo", 1, False, "playlist", False)


@pytest.fixture
def jobs(monkeypatch, tmp_path):
    monkeypatch.setattr(encoders, "cached", lambda ffmpeg="ffmpeg": encoders.CANDIDATES[0])
    monkeypatch.setattr(
        controller_module.cookies, "firefox_available", lambda: False
    )
    monkeypatch.setattr(
        controller_module.probe,
        "probe",
        lambda url, **kwargs: single_link(url),
    )
    monkeypatch.setattr(controller_module, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(
        controller_module.converter,
        "probe_media",
        lambda path, **kwargs: converter.MediaInfo(
            1920, 1080, 60.0, "h264", "aac"
        ),
    )
    double = FakeJobs(tmp_path)
    monkeypatch.setattr(music_job, "run_music_job", double.music)
    monkeypatch.setattr(pipeline, "run_job", double.video)
    return double


@pytest.fixture
def make(tmp_path, jobs):
    made = []

    def build(**fields):
        harness = Harness(tmp_path, jobs, **fields)
        made.append(harness)
        return harness

    yield build
    for harness in made:
        for call in jobs.calls:
            call.release.set()
        # Con límite: un diálogo sin liberar debe fallar, no colgar la suite.
        closer = threading.Thread(target=harness.controller.close, daemon=True)
        closer.start()
        closer.join(WAIT_SECONDS)
        assert not closer.is_alive(), "close() se quedó esperando al hilo del trabajo"


@pytest.fixture
def app(make):
    return make()


def started_call(app, url=SPOTIFY_URL):
    """Arranca un trabajo y devuelve su llamada."""
    before = len(app.jobs.calls)
    assert app.controller.submit(url) == {"ok": True}
    return app.wait_call(before + 1)


def test_a_job_waits_for_the_tools_and_says_so(make):
    """Con el evento sin poner, el trabajo espera y lo registra."""
    tools_ready = threading.Event()
    app = make(tools_ready=tools_ready)

    assert app.controller.submit(YOUTUBE_URL) == {"ok": True}
    wait_until(
        lambda: any("Esperando a que terminen" in text for text in app.log_texts()),
        "no avisó de la espera de herramientas",
    )
    assert app.jobs.calls == []

    tools_ready.set()
    app.wait_call(1)


def test_cancelling_while_waiting_for_the_tools_closes_as_cancelled(make):
    """Cancelar mientras espera lo cierra como cancelado."""
    tools_ready = threading.Event()
    app = make(tools_ready=tools_ready)

    assert app.controller.submit(YOUTUBE_URL) == {"ok": True}
    wait_until(
        lambda: any("Esperando a que terminen" in text for text in app.log_texts()),
        "no avisó de la espera de herramientas",
    )

    assert app.controller.cancel() == {"ok": True}
    app.wait_state("cancelled")
    assert app.jobs.calls == []


def proposal_album(tmp_path, candidates=None, preview=None):
    track = ReleaseTrack("Uno", "Artista", 1, 60.0)
    fetched = Release(
        "spotify", "album", SPOTIFY_URL, "Disco", "Artista", "2022", "", (track, track)
    )
    return music_job.AlbumProposal(
        release=fetched,
        candidates=candidates or [("Artista", 2)],
        choice=ReleaseChoice("Artista", "Disco", "2022"),
        cover_preview=preview,
    )


def proposal_playlist(cover=None, preview=None, declared=0):
    track = ReleaseTrack("Uno", "Artista", 1, 60.0)
    fetched = Release(
        "spotify", "playlist", SPOTIFY_URL, "Lista", "Varios", "", "", (track,)
    )
    return music_job.PlaylistProposal(
        release=fetched,
        choice=ReleaseChoice("Varios", "Lista", "2023"),
        cover=cover,
        cover_preview=preview,
        declared_total=declared or 1,
    )


def candidate(source="youtube", **fields):
    values = {
        "source": source,
        "url": f"https://{source}.test/a",
        "title": "Uno",
        "artist": "Artista",
        "duration": 66.0,
    }
    values.update(fields)
    return Candidate(**values)


def match(source="youtube", diff=6.0, **fields):
    return Match(candidate(source, **fields), "doubt", 0.9, diff)


def review_item(index=1, reason=music_job.REVIEW_DOUBT, matches=None, detail="", preview=""):
    track = ReleaseTrack("Uno", "Artista", index, 60.0, preview_url=preview)
    chosen = (match(),) if matches is None else matches
    return music_job.ReviewItem(index, 3, track, "Artista", reason, chosen, detail)


def queued_track(index=7, place=12):
    return music_job.QueuedTrack(
        index, "Bizcochito", "lossless_fan", 34, place, match("ytmusic", diff=0.0)
    )


# --- Enrutado y cola --------------------------------------------------------------


def test_music_url_goes_to_audio_and_runs_a_music_job(app):
    app.controller.submit(SPOTIFY_URL)
    call = app.wait_call()
    assert app.last_state()["tab"] == "audio"
    assert app.last_state()["state"] == "running"
    assert isinstance(call.request, music_job.MusicRequest)
    assert (
        "Es un enlace de Spotify: se descarga desde la pestaña Audio."
        in app.log_texts()
    )


def test_video_url_runs_the_video_pipeline_with_its_options(make):
    app = make(video_quality="1080", subtitles=True, subtitle_langs="es,en")
    call = started_call(app, YOUTUBE_URL)
    assert isinstance(call.request, pipeline.JobRequest)
    assert call.request.audio_only is False
    assert call.request.playlist is False
    assert call.request.video_quality == "1080"
    assert call.request.subtitles is True
    assert call.request.subtitle_langs == "es,en"
    assert app.of_type("job")[0]["kind"] == "video"
    assert app.of_type("job")[0]["mp3"] is False


def test_video_url_in_audio_runs_the_audio_pipeline(make):
    app = make(tab="audio", audio_format="original", mp3_bitrate="192")
    call = started_call(app, YOUTUBE_URL)
    assert isinstance(call.request, pipeline.JobRequest)
    assert call.request.audio_only is True
    assert call.request.audio_format == "original"
    assert call.request.mp3_bitrate == "192"
    assert app.of_type("job")[0]["kind"] == "video"
    assert app.of_type("job")[0]["mp3"] is True


def test_video_title_reaches_the_log_as_soon_as_ytdlp_knows_it(make):
    app = make()
    call = started_call(app, YOUTUBE_URL)
    call.kwargs["on_title"]("Brutilovah - qué pedazo 😂")
    assert controller_module.VIDEO_TITLE_MESSAGE.format(title="Brutilovah - qué pedazo 😂") in app.log_texts()
    call.finish()


def test_final_summary_uses_the_video_title_not_the_url(make):
    app = make()
    call = started_call(app, YOUTUBE_URL)
    call.kwargs["on_title"]("Primer vídeo")
    call.kwargs["on_title"]("Segundo vídeo")
    call.finish(result=[app.jobs.default_file()])
    app.wait_state("finished")
    assert app.of_type("summary")[-1]["title"] == "Primer vídeo"


def test_music_uses_the_mp3_bitrate_of_the_config(make):
    app = make(mp3_bitrate="256")
    assert started_call(app, SPOTIFY_URL).request.mp3_bitrate == "256"
    app.jobs.calls[0].finish()
    app.wait_state("finished")
    assert started_call(app, BANDCAMP_URL).request.mp3_bitrate == "256"


def test_with_job_running_submit_goes_to_queue_and_keeps_tab(app):
    started_call(app, YOUTUBE_URL)
    assert app.controller.submit(SPOTIFY_URL) == {"ok": True}
    state = app.last_state()
    assert state["tab"] == "video"
    assert state["queue"] == [
        {"service": "spotify", "label": "Spotify", "url": SPOTIFY_URL}
    ]
    assert len(app.jobs.calls) == 1
    assert app.of_type("option")[-1] == {"type": "option", "key": "url", "value": ""}
    assert any("Añadido a la cola" in text for text in app.log_texts())


def test_when_a_job_ends_the_next_one_starts(app):
    first = started_call(app)
    app.controller.submit(SPOTIFY_URL_2)
    first.finish()
    second = app.wait_call(2)
    assert second.request.url == SPOTIFY_URL_2
    assert app.last_state()["queue"] == []
    assert app.last_state()["state"] == "running"


def test_when_a_job_fails_the_next_one_also_starts(app):
    first = started_call(app)
    app.controller.submit(SPOTIFY_URL_2)
    first.finish(error=pipeline.JobError("sin red"))
    second = app.wait_call(2)
    assert second.request.url == SPOTIFY_URL_2
    assert "Error: sin red" in app.log_texts()
    assert [e["state"] for e in app.of_type("state")].count("failed") == 1


def test_unexpected_exception_in_the_worker_is_a_failure(app):
    first = started_call(app)
    first.finish(error=ValueError("raro"))
    app.wait_state("failed")
    assert "Error: ValueError: raro" in app.log_texts()


def test_bad_queued_url_is_skipped_with_a_warning(app):
    first = started_call(app)
    app.controller.enqueue_url("sin esquema")
    app.controller.enqueue_url(SPOTIFY_URL_2)
    first.finish()
    second = app.wait_call(2)
    assert second.request.url == SPOTIFY_URL_2
    assert "No se pudo iniciar sin esquema; se pasa a la siguiente." in app.log_texts()


def test_enqueue_url_when_idle_starts_it_and_when_running_queues_it(app):
    app.controller.enqueue_url("  " + SPOTIFY_URL + "  ")
    call = app.wait_call()
    assert call.request.url == SPOTIFY_URL
    assert app.last_state()["tab"] == "audio"
    app.controller.enqueue_url(YOUTUBE_URL)
    assert app.last_state()["tab"] == "audio"
    assert [q["url"] for q in app.last_state()["queue"]] == [YOUTUBE_URL]
    app.controller.enqueue_url("   ")
    assert len(app.last_state()["queue"]) == 1


def test_remove_queued_takes_out_the_right_one(app):
    started_call(app)
    app.controller.submit(SPOTIFY_URL_2)
    app.controller.submit(YOUTUBE_URL)
    assert app.controller.remove_queued(0) == {"ok": True}
    assert [q["url"] for q in app.last_state()["queue"]] == [YOUTUBE_URL]
    assert "error" in app.controller.remove_queued(5)
    assert "error" in app.controller.remove_queued(True)


def test_inspect_music_decides_by_service_without_calling_ytdlp(app, monkeypatch):
    monkeypatch.setattr(
        controller_module.probe,
        "probe",
        lambda *args, **kwargs: pytest.fail("no debe sondear música"),
    )
    app.controller.set_url(SPOTIFY_URL)

    assert app.controller.inspect(SPOTIFY_URL) == {"ok": True}

    assert app.of_type("link")[-1] == {
        "type": "link",
        "url": SPOTIFY_URL,
        "site": "Spotify",
        "title": "",
        "count": 1,
        "is_list": False,
        "list_kind": "playlist",
        "has_list_param": False,
        "music": True,
        "error": "",
        "seen": None,
    }


def test_inspect_generic_probes_in_a_thread_and_emits_the_link(app, monkeypatch):
    monkeypatch.setattr(
        controller_module.probe,
        "probe",
        lambda url, **kwargs: LinkInfo("X", "Post", 2, True, "post", False),
    )
    app.controller.set_url(YOUTUBE_URL)

    assert app.controller.inspect(YOUTUBE_URL) == {"ok": True}
    wait_until(lambda: app.of_type("link"), "no emitió link")

    assert app.of_type("link")[-1] == {
        "type": "link",
        "url": YOUTUBE_URL,
        "site": "X",
        "title": "Post",
        "count": 2,
        "is_list": True,
        "list_kind": "post",
        "has_list_param": False,
        "music": False,
        "error": "",
        "seen": None,
    }


def test_inspect_reports_the_probe_error(app, monkeypatch):
    def fail(url, **kwargs):
        raise controller_module.probe.ProbeError("no se reconoce")

    monkeypatch.setattr(controller_module.probe, "probe", fail)
    app.controller.set_url(YOUTUBE_URL)

    app.controller.inspect(YOUTUBE_URL)
    wait_until(lambda: app.of_type("link"), "no emitió link")

    event = app.of_type("link")[-1]
    assert event["error"] == "no se reconoce"
    assert event["music"] is False
    assert event["count"] == 0


def test_inspect_result_of_another_url_is_ignored(app, monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def probe(url, **kwargs):
        entered.set()
        release.wait(WAIT_SECONDS)
        return LinkInfo("YouTube", "Viejo", 1, False, "playlist", False)

    monkeypatch.setattr(controller_module.probe, "probe", probe)
    app.controller.set_url(YOUTUBE_URL)
    app.controller.inspect(YOUTUBE_URL)
    assert entered.wait(WAIT_SECONDS)

    app.controller.set_url("https://www.youtube.com/watch?v=otro")
    release.set()
    time.sleep(0.05)

    assert app.of_type("link") == []


def test_inspect_reuses_the_cached_link(app, monkeypatch):
    calls = []

    def probe(url, **kwargs):
        calls.append(url)
        return LinkInfo("YouTube", "Uno", 1, False, "playlist", False)

    monkeypatch.setattr(controller_module.probe, "probe", probe)
    app.controller.set_url(YOUTUBE_URL)

    app.controller.inspect(YOUTUBE_URL)
    wait_until(lambda: app.of_type("link"), "no emitió link")
    app.controller.inspect(YOUTUBE_URL)

    assert calls == [YOUTUBE_URL]
    assert len(app.of_type("link")) == 2


def test_scope_empty_downloads_a_post_and_only_the_first_of_a_playlist(
    app, monkeypatch
):
    def probe(url, **kwargs):
        if "x.com" in url:
            return LinkInfo("X", "Post", 2, True, "post", False)
        return LinkInfo("YouTube", "Lista", 3, True, "playlist", False)

    monkeypatch.setattr(controller_module.probe, "probe", probe)

    post = started_call(app, "https://x.com/u/status/1")
    assert post.request.playlist is True
    post.finish([])
    app.wait_state("finished")

    playlist = started_call(app, "https://www.youtube.com/playlist?list=abc")
    assert playlist.request.playlist is False


def test_scope_empty_single_video_post_uses_one(app, monkeypatch):
    monkeypatch.setattr(
        controller_module.probe,
        "probe",
        lambda url, **kwargs: LinkInfo("X", "Post", 1, False, "post", False),
    )

    call = started_call(app, "https://x.com/u/status/1")

    assert call.request.playlist is False


def test_invalid_scope_is_rejected(app):
    assert "error" in app.controller.submit(YOUTUBE_URL, "otro")
    assert not app.jobs.calls


def test_queued_trim_is_used_and_the_field_is_not_cleared(app):
    first = started_call(app, YOUTUBE_URL)
    app.controller.set_option("trim_from", "1:20")
    app.controller.set_option("trim_to", "3:45")
    queued_url = "https://www.youtube.com/watch?v=def"
    assert app.controller.submit(queued_url, "all") == {"ok": True}

    app.controller.set_option("trim_from", "0:05")
    first.finish([])
    second = app.wait_call(2)

    assert second.request.url == queued_url
    assert second.request.section_from == "1:20"
    assert second.request.section_to == "3:45"
    assert app.controller.ready()["options"]["trim_from"] == "0:05"


def test_inspect_ignores_whitespace_around_the_visible_url(app, monkeypatch):
    monkeypatch.setattr(
        controller_module.probe,
        "probe",
        lambda url, **kwargs: LinkInfo("YouTube", "Uno", 1, False, "playlist", False),
    )
    typed = YOUTUBE_URL + " \n"
    app.controller.set_url(typed)

    app.controller.inspect(typed)
    wait_until(lambda: app.of_type("link"), "no emitió link")

    assert app.of_type("link")[-1]["url"] == YOUTUBE_URL


def test_cancel_during_the_link_probe_ends_the_job(app, monkeypatch):
    entered = threading.Event()
    seen = []

    def probe(url, *, cookie_source, cancel=None, timeout=None):
        seen.append(cancel)
        entered.set()
        cancel.wait(WAIT_SECONDS)
        raise controller_module.probe.ProbeError("cancelado")

    monkeypatch.setattr(controller_module.probe, "probe", probe)

    assert app.controller.submit(YOUTUBE_URL) == {"ok": True}
    assert entered.wait(WAIT_SECONDS)
    app.controller.cancel()
    app.wait_state("cancelled")

    assert seen and seen[0].is_set()


def test_trim_reaches_the_request_and_the_fields_are_cleared(app):
    app.controller.set_option("trim_from", " 1:20 ")
    app.controller.set_option("trim_to", "3:45")

    call = started_call(app, YOUTUBE_URL)

    assert call.request.section_from == "1:20"
    assert call.request.section_to == "3:45"
    assert app.of_type("option")[-1] == {
        "type": "option",
        "key": "trim_to",
        "value": "",
    }
    assert app.controller.ready()["options"]["trim_from"] == ""


@pytest.mark.parametrize("value", ["1:2", "01:60", "3", "1:20:70"])
def test_bad_trim_marks_the_field_and_does_not_start(app, value):
    app.controller.set_option("trim_from", value)

    result = app.controller.submit(YOUTUBE_URL)

    assert result == {"error": controller_module.TRIM_FORMAT_MESSAGE}
    assert app.of_type("field_error")[-1] == {
        "type": "field_error",
        "field": "trim_from",
        "text": controller_module.TRIM_FORMAT_MESSAGE,
    }
    assert not app.jobs.calls


def test_job_event_carries_the_url(app):
    started_call(app, YOUTUBE_URL)
    assert app.of_type("job")[0]["url"] == YOUTUBE_URL


def test_cancel_stops_the_job_empties_the_queue_and_the_player(app):
    started_call(app)
    app.controller.submit(SPOTIFY_URL_2)
    assert app.controller.cancel() == {"ok": True}
    app.wait_state("cancelled")
    assert app.last_state()["queue"] == []
    assert app.player.stops >= 1
    assert len(app.jobs.calls) == 1
    assert "Cancelado. Pulsa Descargar para volver a empezar." in app.log_texts()


def test_cancel_marks_unfinished_rows_cancelled_at_once(app):
    call = started_call(app)
    on_track = call.kwargs["on_track"]
    on_track(TrackUpdate(0, 1, "Uno", "A", PHASE_DONE, "soulseek"))
    on_track(TrackUpdate(1, 2, "Dos", "A", PHASE_CONNECTING, "soulseek", speed=9.0))
    on_track(TrackUpdate(2, 3, "Tres", "A", PHASE_SEARCHING))
    on_track(TrackUpdate(3, 4, "Cuatro", "A", PHASE_FAILED, error="sin datos"))

    app.controller.cancel()

    phases = {i: row["phase"] for i, row in app.controller._tracks.items()}
    assert phases == {
        0: PHASE_DONE,
        1: PHASE_CANCELLED,
        2: PHASE_CANCELLED,
        3: PHASE_FAILED,
    }
    emitted = [e for e in app.of_type("track") if e["phase"] == PHASE_CANCELLED]
    assert sorted(e["index"] for e in emitted) == [1, 2]
    assert all(e["speed"] == 0.0 for e in emitted)


def test_track_updates_after_cancel_are_ignored(app):
    call = started_call(app)
    on_track = call.kwargs["on_track"]
    on_track(TrackUpdate(0, 1, "Uno", "A", PHASE_SEARCHING))
    app.controller.cancel()
    before = len(app.of_type("track"))

    # Un hilo que aún se está cerrando informa tarde de su fase.
    on_track(TrackUpdate(0, 1, "Uno", "A", PHASE_CONNECTING, "soulseek"))

    assert app.controller._tracks[0]["phase"] == PHASE_CANCELLED
    assert len(app.of_type("track")) == before


def test_cancel_stops_the_running_retry_and_drops_the_pending_ones(
    app, tmp_path, monkeypatch
):
    remember_music(app, tmp_path)
    app.controller._tracks[0] = failed_row()
    started = []

    def fake_retry(retry, on_progress, **kwargs):
        started.append(kwargs["cancel"])
        assert kwargs["cancel"].wait(WAIT_SECONDS), "el reintento no se canceló"
        raise pipeline.JobError("cancelado")

    monkeypatch.setattr(music_job, "run_music_retry", fake_retry)
    assert app.controller.retry_track(0, "all") == {"ok": True}
    wait_until(lambda: started, "el reintento no arrancó")
    assert app.controller.retry_track(0, "all") == {"ok": True}

    app.controller.cancel()

    assert started[0].is_set()
    wait_until(lambda: app.controller._retry_job is None, "el reintento no paró")
    time.sleep(0.1)
    assert len(started) == 1


def test_cancel_when_idle_does_nothing(app):
    assert app.controller.cancel() == {"ok": True}
    assert app.player.stops == 0
    assert not app.of_type("job")


def test_empty_url_warns_and_marks_the_field(app):
    result = app.controller.submit("   ")
    assert result == {"error": controller_module.EMPTY_URL_MESSAGE}
    assert app.of_type("field_error")[-1]["field"] == "url"
    assert app.of_type("field_error")[-1]["text"] == controller_module.EMPTY_URL_MESSAGE
    assert app.logs()[-1]["level"] == "error"
    assert not app.jobs.calls


def test_invalid_url_warns_and_marks_the_field(app):
    result = app.controller.submit("www.youtube")
    assert result == {"error": "El enlace no parece válido; revísalo."}
    assert not app.jobs.calls
    app.controller.set_url("www.youtube.com")
    assert app.of_type("field_error")[-1] == {
        "type": "field_error",
        "field": "url",
        "text": "",
    }


def test_invalid_url_with_job_running_does_not_enter_the_queue(app):
    started_call(app)
    assert "error" in app.controller.submit("no vale")
    assert app.last_state()["queue"] == []


def test_spotify_uri_is_valid_but_not_on_other_services(app):
    call = started_call(app, "spotify:album:abc")
    assert call.request.url == "spotify:album:abc"
    assert app.last_state()["tab"] == "audio"


def test_missing_output_dir_blocks_the_start(app):
    app.controller.set_option("output_dir", "   ")
    result = app.controller.submit(YOUTUBE_URL)
    assert result == {"error": "Elige una carpeta destino."}
    assert app.of_type("field_error")[-1]["field"] == "output_dir"
    assert not app.jobs.calls


def test_output_dir_that_cannot_be_created_blocks_the_start(app, tmp_path):
    blocker = tmp_path / "fichero"
    blocker.write_text("x", encoding="utf-8")
    app.controller.set_option("output_dir", str(blocker / "dentro"))
    result = app.controller.submit(YOUTUBE_URL)
    assert "No se pudo crear la carpeta destino" in result["error"]
    assert not app.jobs.calls


def test_paste_routes_to_the_tab_without_starting(app):
    app.dialogs.clipboard = "  " + SPOTIFY_URL + " "
    assert app.controller.paste() == {"ok": True}
    assert app.last_state()["tab"] == "audio"
    assert app.of_type("option")[-1]["value"] == SPOTIFY_URL
    assert not app.jobs.calls


def test_paste_with_empty_clipboard_warns(app):
    app.dialogs.clipboard = "  "
    assert app.controller.paste() == {"error": "El portapapeles no tiene un enlace."}
    assert app.logs()[-1]["level"] == "warn"


def test_each_tab_keeps_its_own_url(app):
    app.controller.set_url("texto de youtube")
    app.controller.set_option("tab", "audio")
    assert app.last_state()["tab"] == "audio"
    assert app.of_type("option")[-1]["value"] == ""
    app.controller.set_option("tab", "video")
    assert app.of_type("option")[-1]["value"] == "texto de youtube"


def test_unknown_tab_is_rejected(app):
    assert "error" in app.controller.set_option("tab", "tidal")


def test_retry_update_uses_the_updater(app, monkeypatch):
    seen = []

    class Result:
        updated = True

    def force_update(config, path):
        seen.append((config, path))
        return Result()

    monkeypatch.setattr(updater, "force_update", force_update)
    call = started_call(app, YOUTUBE_URL)
    assert call.kwargs["on_retry_update"]() is True
    assert seen == [(app.config, app.config_path)]


def test_soulseek_without_account_is_dropped_with_a_warning(app):
    call = started_call(app, SPOTIFY_URL)
    assert "soulseek" not in call.request.source_order
    assert call.request.soulseek is None
    assert "Soulseek no tiene cuenta: se salta." in app.log_texts()


def test_soulseek_only_source_without_account_is_left_for_the_job_to_explain(make):
    app = make(source_off=("ytmusic", "youtube", "soundcloud", "bandcamp"))
    call = started_call(app, SPOTIFY_URL)
    assert call.request.source_order == ("soulseek",)


def test_account_and_sources_reach_the_request(make):
    app = make(
        soulseek_user=" usuario ",
        soulseek_password=PASSWORD,
        source_order=("youtube", "soulseek", "ytmusic", "soundcloud", "bandcamp"),
        source_off=("ytmusic",),
    )
    call = started_call(app, SPOTIFY_URL)
    assert call.request.source_order == ("youtube", "soulseek", "soundcloud", "bandcamp")
    assert call.request.soulseek.user == "usuario"
    assert call.request.soulseek.password == PASSWORD


def test_music_job_receives_all_the_callbacks(app):
    kwargs = started_call(app, SPOTIFY_URL).kwargs
    for name in (
        "on_track",
        "on_source",
        "on_notice",
        "on_warning",
        "on_confirm",
        "on_confirm_playlist",
        "on_review",
        "on_queue_choice",
        "on_retry_update",
        "cancel",
    ):
        assert kwargs[name] is not None, name


# --- Opciones ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "value", "stored"),
    [
        ("tab", "audio", "audio"),
        ("video_quality", "1080", "1080"),
        ("subtitles", True, True),
        ("subtitle_langs", " es,ja ", "es,ja"),
        ("audio_format", "original", "original"),
        ("mp3_bitrate", "192", "192"),
        ("close_when_done", True, True),
        ("play_sound_when_done", True, True),
        ("notify_when_done", False, False),
        ("soulseek_user", " usuario ", "usuario"),
        ("soulseek_password", PASSWORD, PASSWORD),
        ("soulseek_quality", "flac", "flac"),
        ("log_lines", 7, 7),
    ],
)
def test_set_option_writes_the_ini_at_once(app, key, value, stored):
    assert app.controller.set_option(key, value) == {"ok": True}
    assert getattr(load_config(app.config_path), key) == stored


def test_output_dir_option_writes_the_ini_at_once(app, tmp_path):
    target = tmp_path / "otra"
    assert app.controller.set_option("output_dir", str(target)) == {"ok": True}
    assert load_config(app.config_path).output_dir == target


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("subtitles", "sí"),
        ("video_quality", "9999"),
        ("audio_format", "wav"),
        ("tab", "tidal"),
        ("mp3_bitrate", "999"),
        ("soulseek_quality", "ogg"),
        ("soulseek_user", 3),
        ("output_dir", None),
        ("log_lines", -1),
        ("log_lines", True),
        ("no_existe", True),
    ],
)
def test_bad_option_is_rejected_without_writing(app, key, value):
    assert "error" in app.controller.set_option(key, value)
    assert not app.config_path.exists()


def test_write_failure_is_reported(app, tmp_path):
    app.controller._config_path = tmp_path
    result = app.controller.set_option("subtitles", True)
    assert "No se pudo guardar" in result["error"]
    assert app.logs()[-1]["level"] == "error"


def test_set_sources_writes_the_ini_and_describes_the_rows(app):
    order = ["youtube", "soulseek", "ytmusic", "soundcloud", "bandcamp"]
    assert app.controller.set_sources(order, ["soundcloud"]) == {"ok": True}
    saved = load_config(app.config_path)
    assert saved.source_order == tuple(order)
    assert saved.source_off == ("soundcloud",)
    rows = app.of_type("sources")[-1]["rows"]
    assert [row["source"] for row in rows] == order
    assert [row["position"] for row in rows] == [1, 2, 3, None, 4]
    assert rows[0]["label"] == "YouTube"
    assert app.of_type("sources")[-1]["notice"] == (
        "Con una sola marcada, se baja solo de ahí."
    )


def test_last_marked_source_cannot_be_unmarked(app):
    order = list(app.config.source_order)
    assert "error" in app.controller.set_sources(order, order)
    assert app.config.source_off == ()
    assert not app.config_path.exists()
    assert app.of_type("sources")


def test_only_marked_source_is_locked(app):
    order = list(app.config.source_order)
    app.controller.set_sources(order, order[1:])
    event = app.of_type("sources")[-1]
    assert event["rows"][0]["locked"] is True
    assert event["notice"] == "! Es la única marcada: no se puede desmarcar."
    assert event["notice_warn"] is True


@pytest.mark.parametrize(
    "order",
    [
        ["soulseek"],
        ["soulseek", "soulseek", "ytmusic", "youtube", "bandcamp"],
        ["soulseek", "ytmusic", "youtube", "bandcamp", "tidal"],
    ],
)
def test_set_sources_rejects_an_incomplete_order(app, order):
    assert "error" in app.controller.set_sources(order, [])
    assert not app.config_path.exists()


def test_set_sources_rejects_unknown_off(app):
    order = list(app.config.source_order)
    assert "error" in app.controller.set_sources(order, ["tidal"])


def test_account_warning_follows_the_account(app):
    assert app.controller.ready()["sources"]["account_warning"] == (
        "! Soulseek marcado sin cuenta: se saltará."
    )
    app.controller.set_option("soulseek_user", "usuario")
    app.controller.set_option("soulseek_password", PASSWORD)
    assert app.of_type("sources")[-1]["account_warning"] == ""


def test_browse_folder_saves_and_tells_the_view(app, tmp_path):
    target = tmp_path / "elegida"
    app.dialogs.folder_value = str(target)
    assert app.controller.browse_folder() == {"ok": True}
    assert load_config(app.config_path).output_dir == target
    assert app.of_type("option")[-1] == {
        "type": "option",
        "key": "output_dir",
        "value": str(target),
    }


def test_browse_folder_cancelled_changes_nothing(app):
    assert app.controller.browse_folder() == {"ok": True}
    assert not app.config_path.exists()


def test_open_folder_opens_it_or_says_why_not(app, monkeypatch, tmp_path):
    opened = []
    monkeypatch.setattr(
        controller_module.os, "startfile", opened.append, raising=False
    )
    app.controller.set_option("output_dir", str(tmp_path))
    assert app.controller.open_folder() == {"ok": True}
    assert opened == [str(tmp_path)]

    missing = tmp_path / "no-esta"
    app.controller.set_option("output_dir", str(missing))
    assert "error" in app.controller.open_folder()
    assert f"La carpeta no existe: {missing}." in app.log_texts()

    app.controller.set_option("output_dir", " ")
    assert "error" in app.controller.open_folder()
    assert "Elige una carpeta antes de abrirla." in app.log_texts()
    assert len(opened) == 1


def test_open_folder_reports_a_system_error(app, monkeypatch, tmp_path):
    def fail(_path):
        raise OSError("denegado")

    monkeypatch.setattr(controller_module.os, "startfile", fail, raising=False)
    app.controller.set_option("output_dir", str(tmp_path))
    assert "denegado" in app.controller.open_folder()["error"]


def test_open_source_opens_the_page_of_the_track(app, monkeypatch):
    opened = []

    def fake_open(url, new=0):
        opened.append((url, new))
        return True

    monkeypatch.setattr(controller_module.webbrowser, "open", fake_open)
    call = started_call(app)
    call.kwargs["on_track"](
        TrackUpdate(
            2, 3, "Uno", "A", PHASE_FOUND, "youtube", url="https://yt/1"
        )
    )

    assert app.controller.open_source(2) == {"ok": True}
    assert opened == [("https://yt/1", 1)]


@pytest.mark.parametrize("index", [0, 5, -1, None, 1.0])
def test_open_source_rejects_an_index_without_a_row(app, monkeypatch, index):
    opened = []
    monkeypatch.setattr(
        controller_module.webbrowser, "open", lambda url, new=0: opened.append(url)
    )

    assert app.controller.open_source(index) == {
        "error": controller_module.OPEN_SOURCE_NO_TRACK
    }
    assert opened == []


@pytest.mark.parametrize(("index", "row"), [(True, 1), (False, 0), ("0", 0)])
def test_open_source_rejects_bool_or_text_even_with_the_row(
    app, monkeypatch, index, row
):
    opened = []
    monkeypatch.setattr(
        controller_module.webbrowser, "open", lambda url, new=0: opened.append(url)
    )
    call = started_call(app)
    call.kwargs["on_track"](
        TrackUpdate(
            row, row + 1, "Uno", "A", PHASE_FOUND, "youtube", url="https://yt/1"
        )
    )

    assert app.controller.open_source(index) == {
        "error": controller_module.OPEN_SOURCE_NO_TRACK
    }
    assert opened == []


@pytest.mark.parametrize("url", ["", "file:///C:/x", "javascript:alert(1)"])
def test_open_source_rejects_a_page_that_is_not_web(app, monkeypatch, url):
    opened = []
    monkeypatch.setattr(
        controller_module.webbrowser, "open", lambda url, new=0: opened.append(url)
    )
    call = started_call(app)
    call.kwargs["on_track"](
        TrackUpdate(0, 1, "Uno", "A", PHASE_FOUND, "youtube", url=url)
    )

    assert app.controller.open_source(0) == {
        "error": controller_module.OPEN_SOURCE_NO_URL
    }
    assert opened == []


def test_open_source_reports_when_the_browser_cannot_open(app, monkeypatch):
    monkeypatch.setattr(controller_module.webbrowser, "open", lambda url, new=0: False)
    call = started_call(app)
    call.kwargs["on_track"](
        TrackUpdate(0, 1, "Uno", "A", PHASE_FOUND, "youtube", url="https://yt/1")
    )

    assert app.controller.open_source(0) == {
        "error": controller_module.OPEN_SOURCE_NO_BROWSER
    }


def test_open_repository_opens_the_project_page(app, monkeypatch):
    opened = []
    monkeypatch.setattr(controller_module.webbrowser, "open", lambda url, new=0: opened.append(url) or True)

    assert app.controller.open_repository() == {"ok": True}
    assert opened == ["https://github.com/jaimealekos/joseante"]


def test_open_repository_reports_when_the_browser_cannot_open(app, monkeypatch):
    monkeypatch.setattr(controller_module.webbrowser, "open", lambda url, new=0: False)

    assert app.controller.open_repository() == {"error": controller_module.OPEN_SOURCE_NO_BROWSER}


def _push_done_track(app, path, index=0, phase=PHASE_DONE):
    """Mete una fila en la tabla del controller, como haría el trabajo."""
    call = started_call(app)
    call.kwargs["on_track"](
        TrackUpdate(
            index,
            index + 1,
            "Uno",
            "A",
            phase,
            "soulseek",
            ext=".flac",
            path=path,
        )
    )
    return call


def _ready_file(tmp_path, name="uno.flac"):
    path = tmp_path / name
    path.write_bytes(b"audio")
    return path


def test_open_track_file_opens_the_file_of_a_ready_track(app, monkeypatch, tmp_path):
    opened = []
    monkeypatch.setattr(
        controller_module.os, "startfile", opened.append, raising=False
    )
    path = _ready_file(tmp_path)
    _push_done_track(app, str(path))

    assert app.controller.open_track_file(0) == {"ok": True}
    assert opened == [str(path)]


@pytest.mark.parametrize("method", ["open_track_file", "open_track_folder"])
@pytest.mark.parametrize("index", [0, 5, -1, None, 1.0, True, "0"])
def test_open_track_rejects_an_index_without_a_row(app, monkeypatch, method, index):
    opened = []
    monkeypatch.setattr(
        controller_module.os, "startfile", opened.append, raising=False
    )
    monkeypatch.setattr(
        controller_module.subprocess,
        "Popen",
        lambda *args, **kwargs: opened.append(args),
    )

    assert getattr(app.controller, method)(index) == {
        "error": controller_module.OPEN_TRACK_NO_TRACK
    }
    assert opened == []


@pytest.mark.parametrize("method", ["open_track_file", "open_track_folder"])
def test_open_track_rejects_a_track_that_is_not_ready(
    app, monkeypatch, tmp_path, method
):
    opened = []
    monkeypatch.setattr(
        controller_module.os, "startfile", opened.append, raising=False
    )
    monkeypatch.setattr(
        controller_module.subprocess,
        "Popen",
        lambda *args, **kwargs: opened.append(args),
    )
    _push_done_track(app, str(_ready_file(tmp_path)), phase=PHASE_FOUND)

    assert getattr(app.controller, method)(0) == {
        "error": controller_module.OPEN_TRACK_NOT_DONE
    }
    assert opened == []


@pytest.mark.parametrize("method", ["open_track_file", "open_track_folder"])
def test_open_track_rejects_a_ready_track_without_path(app, monkeypatch, method):
    opened = []
    monkeypatch.setattr(
        controller_module.os, "startfile", opened.append, raising=False
    )
    monkeypatch.setattr(
        controller_module.subprocess,
        "Popen",
        lambda *args, **kwargs: opened.append(args),
    )
    _push_done_track(app, "")

    assert getattr(app.controller, method)(0) == {
        "error": controller_module.OPEN_TRACK_NO_PATH
    }
    assert opened == []


def test_open_track_file_says_when_the_file_is_gone(app, monkeypatch, tmp_path):
    opened = []
    monkeypatch.setattr(
        controller_module.os, "startfile", opened.append, raising=False
    )
    missing = tmp_path / "no-esta.flac"
    _push_done_track(app, str(missing))

    expected = controller_module.OPEN_TRACK_MISSING.format(path=missing)
    assert app.controller.open_track_file(0) == {"error": expected}
    assert expected in app.log_texts()
    assert opened == []


def test_open_track_file_reports_a_system_error(app, monkeypatch, tmp_path):
    def fail(_path):
        raise OSError("denegado")

    monkeypatch.setattr(controller_module.os, "startfile", fail, raising=False)
    path = _ready_file(tmp_path)
    _push_done_track(app, str(path))

    result = app.controller.open_track_file(0)

    assert "denegado" in result["error"]
    assert result["error"] in app.log_texts()


@pytest.mark.parametrize(
    "name", ["uno.flac", "Disco, Vol. 1 (mezcla).flac"]
)
def test_open_track_folder_selects_the_file_in_explorer(
    app, monkeypatch, tmp_path, name
):
    calls = []
    monkeypatch.setattr(
        controller_module.subprocess,
        "Popen",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    path = _ready_file(tmp_path, name)
    _push_done_track(app, str(path))

    assert app.controller.open_track_folder(0) == {"ok": True}
    args, kwargs = calls[0]
    assert args == (f'explorer /select,"{path}"',)
    assert kwargs["creationflags"] == controller_module.subprocess.CREATE_NO_WINDOW


def test_open_track_folder_opens_the_folder_when_the_file_is_gone(
    app, monkeypatch, tmp_path
):
    opened = []
    monkeypatch.setattr(
        controller_module.os, "startfile", opened.append, raising=False
    )
    monkeypatch.setattr(
        controller_module.subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("no hay fichero que seleccionar"),
    )
    _push_done_track(app, str(tmp_path / "borrado.flac"))

    assert app.controller.open_track_folder(0) == {"ok": True}
    assert opened == [str(tmp_path)]


def test_open_track_folder_says_when_neither_file_nor_folder_exist(
    app, monkeypatch, tmp_path
):
    opened = []
    monkeypatch.setattr(
        controller_module.os, "startfile", opened.append, raising=False
    )
    missing = tmp_path / "carpeta-borrada" / "uno.flac"
    _push_done_track(app, str(missing))

    expected = controller_module.OPEN_TRACK_MISSING.format(path=missing)
    assert app.controller.open_track_folder(0) == {"error": expected}
    assert expected in app.log_texts()
    assert opened == []


def test_open_track_folder_reports_a_system_error(app, monkeypatch, tmp_path):
    def fail(*_args, **_kwargs):
        raise OSError("denegado")

    monkeypatch.setattr(controller_module.subprocess, "Popen", fail)
    path = _ready_file(tmp_path)
    _push_done_track(app, str(path))

    result = app.controller.open_track_folder(0)

    assert "denegado" in result["error"]
    assert result["error"] in app.log_texts()


# --- Secuencia de un trabajo de música --------------------------------------------


def music_script(tmp_path, app):
    """Trabajo doble: lo que emite `run_music_job` en un álbum de dos pistas."""
    flac = tmp_path / "out" / "Disco" / "uno.flac"
    mp3 = tmp_path / "out" / "Disco" / "dos.mp3"
    flac.parent.mkdir(parents=True)
    flac.write_bytes(b"x" * 2_000_000)
    mp3.write_bytes(b"x" * 1_000_000)

    def script(call):
        kwargs = call.kwargs
        kwargs["on_notice"]("Leyendo datos de Spotify…")
        kwargs["on_confirm"](proposal_album(tmp_path))
        kwargs["on_track"](TrackUpdate(0, 1, "Uno", "A", PHASE_PENDING))
        kwargs["on_track"](TrackUpdate(1, 2, "Dos", "A", PHASE_PENDING))
        kwargs["on_source"](SourceUpdate("soulseek", SOURCE_TRYING, 2, 0))
        call.on_progress(
            pipeline.JobProgress(
                "download", 0.25, 1.0, float("inf"), "Soulseek: 1/2", 2048.0
            )
        )
        kwargs["on_track"](
            TrackUpdate(
                0, 1, "Uno", "A", PHASE_DOWNLOADING, "soulseek", bytes=500, total=2000
            )
        )
        call.on_progress(pipeline.JobProgress("download", 0.5, 2.0, 30.0, "", 4096.0))
        kwargs["on_track"](TrackUpdate(0, 1, "Uno", "A", PHASE_DONE, "soulseek"))
        kwargs["on_track"](
            TrackUpdate(1, 2, "Dos", "A", PHASE_FAILED, "soulseek", error="sin datos")
        )
        return [flac, mp3]

    return script


def test_music_job_sequence_is_the_expected_one(app, jobs, tmp_path):
    jobs.script = music_script(tmp_path, app)
    assert app.controller.submit(SPOTIFY_URL) == {"ok": True}
    dialog = app.wait_dialog("album")
    app.controller.answer(
        dialog["id"], {"artist": "A", "album": "Disco", "year": "2022"}
    )
    app.wait_state("finished")

    kinds = [
        event["type"]
        for event in app.events
        if event["type"] in ("job", "track", "source", "progress", "summary")
    ]
    assert kinds == [
        "job",
        "job",
        "track",
        "track",
        "source",
        "progress",
        "track",
        "progress",
        "track",
        "track",
        "summary",
    ]
    jobs_seen = app.of_type("job")
    assert jobs_seen[0]["title"] == SPOTIFY_URL
    assert jobs_seen[1]["title"] == "A — Disco (2022)"
    assert jobs_seen[1]["total"] == 2
    assert jobs_seen[1]["kind"] == "music"


def test_no_log_repeats_the_progress_line(app, jobs, tmp_path):
    jobs.script = music_script(tmp_path, app)
    app.controller.submit(SPOTIFY_URL)
    dialog = app.wait_dialog("album")
    app.controller.answer(dialog["id"], {"artist": "A", "album": "D", "year": ""})
    app.wait_state("finished")
    assert not [text for text in app.log_texts() if "Soulseek: 1/2" in text]
    assert "Leyendo datos de Spotify…" in app.log_texts()
    assert app.logs()[1]["source"] == "joseante"
    assert [
        event["source"]
        for event in app.logs()
        if event["text"] == "Leyendo datos de Spotify…"
    ] == ["spotify"]


def test_track_and_source_carry_the_fields_of_jobevents(app):
    call = started_call(app)
    update = TrackUpdate(3, 4, "Uno", "A", PHASE_DOWNLOADING, "soulseek", bytes=5)
    call.kwargs["on_track"](update)
    event = app.of_type("track")[-1]
    assert event["index"] == 3
    assert event["phase"] == PHASE_DOWNLOADING
    assert event["bytes"] == 5
    assert event["place"] == -1
    call.kwargs["on_source"](SourceUpdate("youtube", SOURCE_TRYING, 2, 1, "motivo"))
    assert app.of_type("source")[-1] == {
        "type": "source",
        "source": "youtube",
        "state": SOURCE_TRYING,
        "pending": 2,
        "found": 1,
        "reason": "motivo",
    }


def test_single_track_without_proposal_takes_its_title_from_the_row(app):
    call = started_call(app)
    call.kwargs["on_track"](TrackUpdate(0, 1, "Uno", "Artista", PHASE_PENDING))
    call.kwargs["on_track"](TrackUpdate(0, 1, "Uno", "Artista", PHASE_DOWNLOADING))
    seen = app.of_type("job")
    assert len(seen) == 2
    assert seen[1]["title"] == "Artista — Uno"
    assert seen[1]["total"] == 1


def test_progress_event_has_null_eta_when_unknown_and_real_bytes(app):
    call = started_call(app)
    call.kwargs["on_track"](
        TrackUpdate(0, 1, "U", "A", PHASE_DOWNLOADING, bytes=700, total=1000)
    )
    call.on_progress(
        pipeline.JobProgress("download", 0.3, 1.0, float("inf"), "Pista 1/2", 2.0)
    )
    event = app.of_type("progress")[-1]
    assert event["eta"] is None
    assert event["stage"] == "download"
    assert event["fraction"] == 0.3
    assert event["speed"] == 2.0
    assert event["bytes_done"] == 700
    assert event["message"] == "Pista 1/2"
    assert event["label"] == "bajando audio"
    call.on_progress(pipeline.JobProgress("download", 0.4, 1.0, 12.0, "", 2.0))
    assert app.of_type("progress")[-1]["eta"] == 12.0


def test_bytes_done_counts_finished_tracks_by_their_last_total(app):
    call = started_call(app)
    on_track = call.kwargs["on_track"]
    on_track(TrackUpdate(0, 1, "U", "A", PHASE_DOWNLOADING, bytes=400, total=1000))
    on_track(TrackUpdate(0, 1, "U", "A", PHASE_DONE))
    on_track(TrackUpdate(1, 2, "D", "A", PHASE_DOWNLOADING, bytes=30, total=500))
    on_track(TrackUpdate(2, 3, "T", "A", PHASE_FAILED, bytes=0, total=0))
    call.on_progress(pipeline.JobProgress("download", 0.3, 1.0, 1.0, "", 0.0))
    assert app.of_type("progress")[-1]["bytes_done"] == 1030


def test_progress_after_the_end_is_ignored(app):
    call = started_call(app)
    call.finish()
    app.wait_state("finished")
    count = len(app.of_type("progress"))
    call.on_progress(pipeline.JobProgress("download", 0.3, 1.0, 1.0, "", 0.0))
    assert len(app.of_type("progress")) == count


def test_progress_paints_the_taskbar(app):
    call = started_call(app)
    call.on_progress(pipeline.JobProgress("download", 0.3, 1.0, 1.0, "", 0.0))
    assert ("value", 0.3) in app.taskbar.calls


def test_video_stage_labels(make):
    app = make()
    call = started_call(app, YOUTUBE_URL)
    call.on_progress(pipeline.JobProgress("convert", 0.6, 1.0, 1.0, "", 0.0))
    assert app.of_type("progress")[-1]["label"] == "convirtiendo a H.264"


def test_summary_lists_failures_format_folder_and_time(app, jobs, tmp_path):
    jobs.script = music_script(tmp_path, app)
    app.controller.submit(SPOTIFY_URL)
    dialog = app.wait_dialog("album")
    app.now += 30.0
    app.controller.answer(dialog["id"], {"artist": "A", "album": "Disco", "year": ""})
    app.wait_state("finished")
    summary = app.of_type("summary")[-1]
    assert summary["kind"] == "music"
    assert summary["title"] == "A — Disco"
    assert summary["done"] == 2
    assert summary["total"] == 2
    assert summary["format"] == "1 FLAC, 1 MP3, 3,0 MB"
    assert summary["folder"] == str(tmp_path / "out" / "Disco")
    assert summary["elapsed"] == 30.0
    assert summary["failed"] == [
        {
            "number": 2,
            "title": "Dos",
            "phase": PHASE_FAILED,
            "source": "soulseek",
            "reason": "sin datos",
        }
    ]


def test_summary_counts_missing_tracks_and_skipped_ones(app, tmp_path):
    call = started_call(app)
    thread, _result = app.run_dialog(call.kwargs["on_confirm"], proposal_album(tmp_path))
    dialog = app.wait_dialog("album")
    app.controller.answer(dialog["id"], {"artist": "A", "album": "D", "year": ""})
    thread.join(WAIT_SECONDS)
    call.kwargs["on_track"](TrackUpdate(1, 2, "Dos", "A", PHASE_SKIPPED))
    call.finish(result=[app.jobs.default_file()])
    app.wait_state("finished")
    summary = app.of_type("summary")[-1]
    assert summary["text"] == "incompleto, faltan 1"
    assert summary["failed"][0]["reason"] == "la saltaste en la revisión"
    assert f"Guardado en {app.jobs.default_file()}. Faltan 1." in app.log_texts()
    assert app.logs()[-1]["level"] == "warn"


@pytest.mark.parametrize(
    ("url", "unit"),
    [(SPOTIFY_URL, "pistas"), (YOUTUBE_URL, "elementos")],
)
def test_final_line_names_the_folder(app, tmp_path, url, unit):
    call = started_call(app, url)
    one = tmp_path / "out" / "a.mp3"
    two = tmp_path / "out" / "b.mp3"
    one.parent.mkdir(parents=True, exist_ok=True)
    one.write_bytes(b"1")
    two.write_bytes(b"2")
    call.finish(result=[one, two])
    app.wait_state("finished")
    assert f"2 {unit} guardadas en {one.parent}." in [
        text.replace("guardados", "guardadas") for text in app.log_texts()
    ]
    assert app.logs()[-1]["level"] == "ok"


def test_finished_job_paints_the_taskbar_full(app):
    call = started_call(app)
    call.finish()
    app.wait_state("finished")
    assert ("state", "done") in app.taskbar.calls
    assert ("value", 1.0) in app.taskbar.calls


def test_failed_job_leaves_no_row_frozen_in_an_active_phase(app):
    call = started_call(app)
    call.kwargs["on_track"](TrackUpdate(0, 1, "Uno", "A", PHASE_SEARCHING))
    call.kwargs["on_track"](TrackUpdate(1, 2, "Dos", "A", PHASE_DONE, "soulseek"))
    call.finish(error=pipeline.JobError("mal"))
    app.wait_state("failed")
    phases = {i: row["phase"] for i, row in app.controller._tracks.items()}
    assert phases == {0: PHASE_CANCELLED, 1: PHASE_DONE}


def test_failed_and_cancelled_use_the_names_of_the_taskbar(app):
    call = started_call(app)
    call.finish(error=pipeline.JobError("mal"))
    app.wait_state("failed")
    assert ("state", "error") in app.taskbar.calls
    started_call(app)
    app.controller.cancel()
    app.wait_state("cancelled")
    assert ("state", "cancelled") in app.taskbar.calls


def test_clock_gives_elapsed_in_the_state_and_keeps_it_at_the_end(app):
    call = started_call(app)
    assert app.last_state()["elapsed"] == 0.0
    app.now += 42.0
    call.finish()
    app.wait_state("finished")
    assert app.last_state()["elapsed"] == 42.0


def test_ticker_sends_state_while_running_and_stops_at_the_end(app, monkeypatch):
    monkeypatch.setattr(controller_module, "TICK_SECONDS", 0.01)
    call = started_call(app)
    app.now += 7.0
    wait_until(lambda: app.last_state()["elapsed"] == 7.0, "el reloj no avanzó")
    call.finish()
    app.wait_state("finished")
    count = len(app.of_type("state"))
    time.sleep(0.05)
    assert len(app.of_type("state")) == count


def test_sound_only_when_the_option_says_so(make, monkeypatch):
    import winsound

    beeps = []
    monkeypatch.setattr(winsound, "MessageBeep", beeps.append)
    quiet = make()
    started_call(quiet).finish()
    quiet.wait_state("finished")
    assert beeps == []
    noisy = make(play_sound_when_done=True)
    started_call(noisy).finish()
    wait_until(lambda: beeps == [winsound.MB_ICONASTERISK], "no sonó")


def test_close_when_done_emits_close_only_without_queue(make):
    app = make(close_when_done=True)
    first = started_call(app)
    app.controller.submit(SPOTIFY_URL_2)
    first.finish()
    second = app.wait_call(2)
    assert not app.of_type("close")
    second.finish()
    wait_until(lambda: app.of_type("close"), "no pidió cerrar")


def test_no_close_on_failure_even_with_the_option(make):
    app = make(close_when_done=True)
    started_call(app).finish(error=pipeline.JobError("mal"))
    app.wait_state("failed")
    assert not app.of_type("close")


# --- Cierre de ventana ------------------------------------------------------------


def test_close_with_job_running_cancels_waits_and_saves(app):
    call = started_call(app)
    app.controller.submit(SPOTIFY_URL_2)
    app.config.subtitles = True
    app.controller.close()
    assert call.kwargs["cancel"].is_set()
    assert app.player.stops >= 1
    assert load_config(app.config_path).subtitles is True
    assert len(app.jobs.calls) == 1
    assert not app.of_type("close")


def test_close_releases_an_open_dialog(app, tmp_path):
    call = started_call(app)
    thread, result = app.run_dialog(call.kwargs["on_confirm"], proposal_album(tmp_path))
    app.wait_dialog("album")
    app.controller.close()
    thread.join(WAIT_SECONDS)
    assert not thread.is_alive()
    assert result["value"] is None


def test_close_when_idle_saves(app):
    app.controller.close()
    assert app.config_path.exists()


def test_close_during_finish_does_not_start_the_next_job(app):
    first = started_call(app)
    app.controller.submit(SPOTIFY_URL_2)
    closer = threading.Thread(target=app.controller.close, daemon=True)
    closer.start()
    closer.join(WAIT_SECONDS)
    assert not closer.is_alive()
    first.finish()
    assert len(app.jobs.calls) == 1


# --- Bitácora ---------------------------------------------------------------------


def test_same_notice_twice_gives_one_line_with_repeat_two(app):
    call = started_call(app)
    call.kwargs["on_warning"]("Límite del servidor.")
    call.kwargs["on_warning"]("Límite del servidor.")
    lines = [e for e in app.logs() if e["text"] == "Límite del servidor."]
    assert [line["repeat"] for line in lines] == [1, 2]
    assert lines[0]["id"] == lines[1]["id"]
    assert lines[1]["level"] == "warn"
    snapshot = [
        line
        for line in app.controller.ready()["log"]
        if line["text"] == "Límite del servidor."
    ]
    assert len(snapshot) == 1
    assert snapshot[0]["repeat"] == 2


def test_different_message_in_between_starts_a_new_line(app):
    call = started_call(app)
    call.kwargs["on_notice"]("uno")
    call.kwargs["on_notice"]("dos")
    call.kwargs["on_notice"]("uno")
    ones = [e for e in app.logs() if e["text"] == "uno"]
    assert [line["repeat"] for line in ones] == [1, 1]
    assert ones[0]["id"] != ones[1]["id"]


def test_same_text_with_another_level_is_another_line(app):
    call = started_call(app)
    call.kwargs["on_notice"]("igual")
    call.kwargs["on_warning"]("igual")
    assert [e["level"] for e in app.logs() if e["text"] == "igual"] == ["info", "warn"]


def test_log_line_has_all_its_fields_and_a_clock_time(app):
    line = app.logs()[0]
    assert line["text"] == "Pega un enlace y pulsa Descargar."
    assert line["source"] == "joseante"
    assert line["level"] == "info"
    assert line["repeat"] == 1
    assert len(line["time"]) == 8
    assert line["time"][2] == ":"


def test_log_keeps_only_the_last_lines(app, monkeypatch):
    call = started_call(app)
    limit = controller_module.LOG_MAX_LINES
    for number in range(limit + 5):
        call.kwargs["on_notice"](f"línea {number}")
    lines = app.controller.ready()["log"]
    assert len(lines) == limit
    assert lines[-1]["text"] == f"línea {limit + 4}"


def test_copy_log_copies_plain_text_with_repeats(app):
    call = started_call(app)
    call.kwargs["on_notice"]("doble")
    call.kwargs["on_notice"]("doble")
    assert app.controller.copy_log() == {"ok": True}
    text = app.dialogs.copied[-1]
    assert "Pega un enlace y pulsa Descargar." in text
    assert "doble ×2" in text
    assert "doble\n" not in text


# --- Diálogos ---------------------------------------------------------------------


DIALOG_CASES = [
    pytest.param(
        "artist",
        lambda tmp_path, kwargs: (kwargs["on_choose_artist"], [("Rosalía", 3), ("Otro", 1)]),
        "  Rosalía ",
        "Rosalía",
        YOUTUBE_URL,
        id="artist",
    ),
    pytest.param(
        "album",
        lambda tmp_path, kwargs: (kwargs["on_confirm"], proposal_album(tmp_path)),
        {"artist": " A ", "album": " B ", "year": "2020"},
        ReleaseChoice("A", "B", "2020"),
        SPOTIFY_URL,
        id="album",
    ),
    pytest.param(
        "playlist",
        lambda tmp_path, kwargs: (
            kwargs["on_confirm_playlist"],
            proposal_playlist(cover=Path("portada.jpg")),
        ),
        {"name": "Lista", "year": "", "artist": "Varios"},
        music_job.PlaylistReply(ReleaseChoice("Varios", "Lista", ""), Path("portada.jpg")),
        SPOTIFY_URL,
        id="playlist",
    ),
    pytest.param(
        "review",
        lambda tmp_path, kwargs: (kwargs["on_review"], [review_item()]),
        [{"index": 1, "skip": False, "candidate": 0, "link": ""}],
        [music_job.ReviewDecision(1, match().candidate)],
        SPOTIFY_URL,
        id="review",
    ),
    pytest.param(
        "queue",
        lambda tmp_path, kwargs: (kwargs["on_queue_choice"], [queued_track()]),
        music_job.QUEUE_USE_ALTERNATIVE,
        music_job.QUEUE_USE_ALTERNATIVE,
        SPOTIFY_URL,
        id="queue",
    ),
]


@pytest.mark.parametrize(("kind", "build", "answer", "expected", "url"), DIALOG_CASES)
def test_dialog_blocks_until_answer_and_returns_the_value(
    app, tmp_path, kind, build, answer, expected, url
):
    call = started_call(app, url)
    callback, argument = build(tmp_path, call.kwargs)
    thread, result = app.run_dialog(callback, argument)
    dialog = app.wait_dialog(kind)
    time.sleep(0.02)
    assert thread.is_alive(), "el diálogo no bloquea el hilo"
    assert ("paused",) in app.taskbar.calls

    assert app.controller.answer(dialog["id"], answer) == {"ok": True}
    thread.join(WAIT_SECONDS)
    assert not thread.is_alive()
    assert result["value"] == expected
    assert app.of_type("dialog_close")[-1] == {"type": "dialog_close", "id": dialog["id"]}
    assert app.taskbar.calls[-1] == ("state", "running")


@pytest.mark.parametrize(
    ("kind", "build", "cancelled"),
    [
        pytest.param(
            "artist",
            lambda tmp_path, kwargs: (kwargs["on_choose_artist"], [("A", 1)]),
            None,
            id="artist",
        ),
        pytest.param(
            "album",
            lambda tmp_path, kwargs: (kwargs["on_confirm"], proposal_album(tmp_path)),
            None,
            id="album",
        ),
        pytest.param(
            "playlist",
            lambda tmp_path, kwargs: (kwargs["on_confirm_playlist"], proposal_playlist()),
            None,
            id="playlist",
        ),
        pytest.param(
            "review",
            lambda tmp_path, kwargs: (kwargs["on_review"], [review_item()]),
            None,
            id="review",
        ),
        pytest.param(
            "queue",
            lambda tmp_path, kwargs: (kwargs["on_queue_choice"], [queued_track()]),
            music_job.QUEUE_WAIT,
            id="queue",
        ),
    ],
)
def test_cancel_releases_each_dialog_without_hanging(app, jobs, tmp_path, kind, build, cancelled):
    """El propio hilo del trabajo espera en el diálogo: solo cancelar puede liberarlo."""
    returned = []

    def script(call):
        callback, argument = build(tmp_path, call.kwargs)
        returned.append(callback(argument))
        raise pipeline.JobError("cancelado")

    jobs.script = script
    app.controller.submit(YOUTUBE_URL if kind == "artist" else SPOTIFY_URL)
    dialog = app.wait_dialog(kind)
    app.controller.cancel()
    app.wait_state("cancelled")
    assert returned == [cancelled]
    assert app.of_type("dialog_close")[-1]["id"] == dialog["id"]
    assert "error" in app.controller.answer(dialog["id"], None)


@pytest.mark.parametrize(
    ("build", "kind"),
    [
        (lambda tmp_path, kw: (kw["on_confirm"], proposal_album(tmp_path)), "album"),
        (lambda tmp_path, kw: (kw["on_confirm_playlist"], proposal_playlist()), "playlist"),
        (lambda tmp_path, kw: (kw["on_choose_artist"], [("A", 1)]), "artist"),
    ],
)
def test_answering_none_cancels_the_whole_job(app, tmp_path, build, kind):
    call = started_call(app, YOUTUBE_URL if kind == "artist" else SPOTIFY_URL)
    callback, argument = build(tmp_path, call.kwargs)
    thread, result = app.run_dialog(callback, argument)
    dialog = app.wait_dialog(kind)
    assert app.controller.answer(dialog["id"], None) == {"ok": True}
    thread.join(WAIT_SECONDS)
    assert result["value"] is None
    assert call.kwargs["cancel"].is_set()
    assert app.player.stops >= 1


def test_dialog_asked_after_cancel_returns_at_once(app, tmp_path):
    call = started_call(app)
    on_confirm = call.kwargs["on_confirm"]
    app.controller.cancel()
    assert on_confirm(proposal_album(tmp_path)) is None
    assert not app.of_type("dialog")


def test_answer_to_an_unknown_dialog_is_an_error(app):
    assert "error" in app.controller.answer(99, "esperar")


def test_album_dialog_data_and_validation(app, tmp_path):
    call = started_call(app)
    preview = tmp_path / "p.png"
    preview.write_bytes(b"png")
    proposal = proposal_album(tmp_path, [("A", 1), ("B" * 70, 2)], preview)
    thread, result = app.run_dialog(call.kwargs["on_confirm"], proposal)
    dialog = app.wait_dialog("album")
    data = dialog["data"]
    assert data["artist"] == "Artista"
    assert data["album"] == "Disco"
    assert data["year"] == "2022"
    assert data["footer"] == "Spotify · 2 pistas"
    assert data["warning"] == controller_module.ALBUM_WARNING_MESSAGE
    assert data["candidates"][0] == {"name": "A", "count": 1, "label": "A  (1 pista)"}
    assert data["candidates"][1]["name"] == "B" * 70
    assert "…" in data["candidates"][1]["label"]
    assert data["cover"] == "data:image/png;base64," + base64.b64encode(b"png").decode()
    assert data["folder"] == "Artista - 2022 - Disco"
    assert "Confirma los datos del álbum." in app.log_texts()

    cases = [
        ({"artist": " ", "album": "B", "year": ""}, controller_module.ALBUM_ERROR_ARTIST, "artist"),
        ({"artist": "A", "album": " ", "year": ""}, controller_module.ALBUM_ERROR_NAME, "album"),
        ({"artist": "A", "album": "B", "year": "99"}, controller_module.ALBUM_ERROR_YEAR, "year"),
        ({"artist": "A", "album": "B", "year": "20a0"}, controller_module.ALBUM_ERROR_YEAR, "year"),
    ]
    for value, message, field in cases:
        assert app.controller.answer(dialog["id"], value) == {"error": message}
        update = app.of_type("dialog_update")[-1]
        assert update["data"] == {"error": message, "field": field}
    assert thread.is_alive()

    app.controller.answer(dialog["id"], {"artist": "A", "album": "B", "year": ""})
    thread.join(WAIT_SECONDS)
    assert result["value"] == ReleaseChoice("A", "B", "")
    assert "Álbum: A — B." in app.log_texts()


def test_album_answer_of_the_wrong_type_is_rejected(app, tmp_path):
    call = started_call(app)
    thread, _result = app.run_dialog(call.kwargs["on_confirm"], proposal_album(tmp_path))
    dialog = app.wait_dialog("album")
    assert "error" in app.controller.answer(dialog["id"], "texto")
    assert thread.is_alive()
    app.controller.cancel()


def test_album_without_a_preview_has_no_cover(app, tmp_path):
    call = started_call(app)
    missing = tmp_path / "no-esta.png"
    app.run_dialog(call.kwargs["on_confirm"], proposal_album(tmp_path, preview=missing))
    dialog = app.wait_dialog("album")
    assert dialog["data"]["cover"] is None
    assert app.logs()[-1]["level"] == "warn"
    assert "No se pudo leer la portada" in app.logs()[-1]["text"]
    app.controller.cancel()


def test_folder_preview_goes_through_answer_without_closing(app, tmp_path):
    call = started_call(app)
    thread, _result = app.run_dialog(call.kwargs["on_confirm"], proposal_album(tmp_path))
    dialog = app.wait_dialog("album")
    value = {"preview": True, "artist": "Xx", "album": "Yy", "year": "2001"}
    assert app.controller.answer(dialog["id"], value) == {"ok": True}
    assert app.of_type("dialog_update")[-1]["data"] == {"folder": "Xx - 2001 - Yy"}
    assert thread.is_alive()
    app.controller.cancel()


def test_playlist_dialog_data_validation_and_log(app):
    call = started_call(app)
    proposal = proposal_playlist(declared=9)
    thread, result = app.run_dialog(call.kwargs["on_confirm_playlist"], proposal)
    dialog = app.wait_dialog("playlist")
    data = dialog["data"]
    assert data["name"] == "Lista"
    assert data["artist"] == "Varios"
    assert data["year"] == "2023"
    assert data["folder"] == "Varios - 2023 - Lista"
    assert data["info"].startswith("1 pista. Cada pista conserva")
    assert "Spotify solo dio 1 de las 9 pistas" in data["warning"]
    assert data["cover"] is None

    answer = app.controller.answer
    assert answer(dialog["id"], {"name": " ", "year": "", "artist": "A"}) == {
        "error": "Escribe el nombre de la playlist."
    }
    assert answer(dialog["id"], {"name": "N", "year": "12", "artist": "A"}) == {
        "error": controller_module.ALBUM_ERROR_YEAR
    }
    assert answer(dialog["id"], {"name": "N", "year": "", "artist": " "}) == {
        "error": "Escribe el artista del álbum."
    }
    assert answer(dialog["id"], {"name": "N", "year": "2001", "artist": "A"}) == {"ok": True}
    thread.join(WAIT_SECONDS)
    assert result["value"] == music_job.PlaylistReply(ReleaseChoice("A", "N", "2001"), None)
    assert "Playlist: N (2001), 1 pista." in app.log_texts()


def test_playlist_without_missing_tracks_has_no_warning(app):
    call = started_call(app)
    app.run_dialog(call.kwargs["on_confirm_playlist"], proposal_playlist())
    assert app.wait_dialog("playlist")["data"]["warning"] == ""
    app.controller.cancel()


def test_choose_image_loads_a_preview_and_the_answer_uses_it(app, monkeypatch, tmp_path):
    source = tmp_path / "nueva.jpg"
    gate = threading.Event()

    def make_preview(cover, dest):
        gate.wait(WAIT_SECONDS)
        dest.write_bytes(b"png nuevo")
        return dest

    monkeypatch.setattr(converter, "make_cover_preview", make_preview)
    call = started_call(app)
    thread, result = app.run_dialog(call.kwargs["on_confirm_playlist"], proposal_playlist())
    dialog = app.wait_dialog("playlist")
    app.dialogs.image_value = str(source)
    assert app.controller.choose_image(dialog["id"]) == {"ok": True}
    assert app.of_type("dialog_update")[-1]["data"] == {
        "loading": True,
        "choose_label": "Cargando…",
    }
    value = {"name": "N", "year": "", "artist": "A"}
    assert "error" in app.controller.answer(dialog["id"], value)
    assert "error" in app.controller.choose_image(dialog["id"])
    assert thread.is_alive()

    gate.set()
    wait_until(lambda: "cover" in app.of_type("dialog_update")[-1]["data"], "sin portada")
    data = app.of_type("dialog_update")[-1]["data"]
    assert data["loading"] is False
    assert data["cover"] == "data:image/png;base64," + base64.b64encode(b"png nuevo").decode()
    assert str(tmp_path) not in str(data)

    assert app.controller.answer(dialog["id"], value) == {"ok": True}
    thread.join(WAIT_SECONDS)
    assert result["value"].cover == source


def test_choose_image_failure_keeps_the_old_cover_and_says_why(app, monkeypatch, tmp_path):
    def make_preview(cover, dest):
        raise converter.ConversionError("formato raro")

    monkeypatch.setattr(converter, "make_cover_preview", make_preview)
    call = started_call(app)
    old = Path("vieja.jpg")
    thread, result = app.run_dialog(
        call.kwargs["on_confirm_playlist"], proposal_playlist(cover=old)
    )
    dialog = app.wait_dialog("playlist")
    app.dialogs.image_value = str(tmp_path / "mala.jpg")
    app.controller.choose_image(dialog["id"])
    message = "No se pudo usar esa imagen: formato raro."
    wait_until(lambda: message in app.log_texts(), "no avisó")
    assert app.of_type("dialog_update")[-1]["data"] == {
        "loading": False,
        "choose_label": "Elegir imagen…",
        "error": message,
    }
    app.controller.answer(dialog["id"], {"name": "N", "year": "", "artist": "A"})
    thread.join(WAIT_SECONDS)
    assert result["value"].cover == old


def test_choose_image_cancelled_changes_nothing(app):
    call = started_call(app)
    app.run_dialog(call.kwargs["on_confirm_playlist"], proposal_playlist())
    dialog = app.wait_dialog("playlist")
    assert app.controller.choose_image(dialog["id"]) == {"ok": True}
    assert not app.of_type("dialog_update")
    app.controller.cancel()


def test_choose_image_needs_a_playlist_dialog(app, tmp_path):
    assert "error" in app.controller.choose_image(1)
    call = started_call(app)
    app.run_dialog(call.kwargs["on_confirm"], proposal_album(tmp_path))
    dialog = app.wait_dialog("album")
    assert "error" in app.controller.choose_image(dialog["id"])
    app.controller.cancel()


def test_preview_finished_after_closing_is_discarded(app, monkeypatch, tmp_path):
    gate = threading.Event()
    done = threading.Event()

    def make_preview(cover, dest):
        gate.wait(WAIT_SECONDS)
        done.set()
        return dest

    monkeypatch.setattr(converter, "make_cover_preview", make_preview)
    call = started_call(app)
    app.run_dialog(call.kwargs["on_confirm_playlist"], proposal_playlist())
    dialog = app.wait_dialog("playlist")
    app.dialogs.image_value = str(tmp_path / "x.jpg")
    app.controller.choose_image(dialog["id"])
    app.controller.cancel()
    count = len(app.of_type("dialog_update"))
    gate.set()
    done.wait(WAIT_SECONDS)
    time.sleep(0.02)
    assert len(app.of_type("dialog_update")) == count


def test_artist_dialog_data_and_validation(app):
    call = started_call(app, YOUTUBE_URL)
    thread, result = app.run_dialog(
        call.kwargs["on_choose_artist"], [("Rosalía", 3), ("Tokischa", 1)]
    )
    dialog = app.wait_dialog("artist")
    assert dialog["data"]["candidates"][0]["label"] == "Rosalía  (3 pistas)"
    assert dialog["data"]["help"] == controller_module.ARTIST_HELP_MESSAGE
    assert controller_module.ARTIST_OPEN_MESSAGE in app.log_texts()
    assert app.controller.answer(dialog["id"], "  ") == {
        "error": controller_module.ARTIST_ERROR_MESSAGE
    }
    assert app.controller.answer(dialog["id"], 5) == {
        "error": controller_module.ARTIST_ERROR_MESSAGE
    }
    assert thread.is_alive()
    app.controller.answer(dialog["id"], "Otro nombre")
    thread.join(WAIT_SECONDS)
    assert result["value"] == "Otro nombre"
    assert "Artista del álbum: Otro nombre." in app.log_texts()


def test_on_queue_choice_emits_kind_queue_and_returns_wait(app, monkeypatch):
    monkeypatch.setattr(controller_module.time, "time", lambda: 1234.5)
    call = started_call(app)
    thread, result = app.run_dialog(
        call.kwargs["on_queue_choice"], [queued_track(), queued_track(8, -1)]
    )
    dialog = app.wait_dialog("queue")
    data = dialog["data"]
    assert data["wait_value"] == music_job.QUEUE_WAIT
    assert data["alternative_value"] == music_job.QUEUE_USE_ALTERNATIVE
    assert data["auto_value"] == music_job.QUEUE_USE_ALTERNATIVE
    assert data["auto_seconds"] == 30
    assert data["opened_at"] == 1234.5
    assert data["header"] == "2 pistas no bajarán de inmediato"
    first, second = data["tracks"]
    assert first["number"] == 7
    assert first["title"] == "Bizcochito"
    assert first["user"] == "lossless_fan"
    assert first["position"] == "puesto 12"
    assert first["alternative"] == "YouTube Music · 1:06 (±0 s)"
    assert second["position"] == "cola anunciada 34"
    assert app.controller.answer(dialog["id"], music_job.QUEUE_WAIT) == {"ok": True}
    thread.join(WAIT_SECONDS)
    assert result["value"] == music_job.QUEUE_WAIT
    assert "Cola de Soulseek: se espera." in app.log_texts()


def test_on_queue_choice_returns_the_alternative(app):
    call = started_call(app)
    thread, result = app.run_dialog(call.kwargs["on_queue_choice"], [queued_track()])
    dialog = app.wait_dialog("queue")
    assert app.controller.answer(dialog["id"], music_job.QUEUE_USE_ALTERNATIVE) == {"ok": True}
    thread.join(WAIT_SECONDS)
    assert result["value"] == music_job.QUEUE_USE_ALTERNATIVE
    assert "Cola de Soulseek: se usa la alternativa." in app.log_texts()
    assert dialog["data"]["header"] == "1 pista no bajará de inmediato"


def test_queue_escape_waits_and_bad_value_is_rejected(app):
    call = started_call(app)
    thread, result = app.run_dialog(call.kwargs["on_queue_choice"], [queued_track()])
    dialog = app.wait_dialog("queue")
    assert "error" in app.controller.answer(dialog["id"], "otra cosa")
    assert thread.is_alive()
    assert app.controller.answer(dialog["id"], None) == {"ok": True}
    thread.join(WAIT_SECONDS)
    assert result["value"] == music_job.QUEUE_WAIT
    assert not call.kwargs["cancel"].is_set()


class DeadlineEvent:
    """Evento del diálogo con la espera del plazo sustituida."""

    def __init__(self, event, seconds, on_timeout):
        self._event = event
        self._seconds = seconds
        self._on_timeout = on_timeout

    def wait(self, timeout=None):
        if timeout == self._seconds:
            return self._on_timeout()
        return self._event.wait(timeout)

    def __getattr__(self, name):
        return getattr(self._event, name)


def fake_queue_deadline(monkeypatch, seconds, expire, on_timeout=None):
    """Sustituye solo la espera del diálogo: vence al momento o espera la respuesta."""
    real_open = controller_module.Controller._open_dialog

    def open_dialog(self, *args, **kwargs):
        dialog = real_open(self, *args, **kwargs)
        if dialog.kind != "queue":
            return dialog
        real_event = dialog.event

        def deadline():
            if on_timeout is not None:
                on_timeout()
            return False if expire else real_event.wait(None)

        dialog.event = DeadlineEvent(real_event, seconds, deadline)
        return dialog

    monkeypatch.setattr(controller_module.Controller, "_open_dialog", open_dialog)


def test_queue_choice_without_answer_uses_the_alternative(make, monkeypatch):
    fake_queue_deadline(monkeypatch, 1, expire=True)
    app = make(soulseek_queue_auto=1)
    call = started_call(app)
    thread, result = app.run_dialog(call.kwargs["on_queue_choice"], [queued_track()])
    dialog = app.wait_dialog("queue")
    assert dialog["data"]["auto_seconds"] == 1

    thread.join(WAIT_SECONDS)

    assert result["value"] == music_job.QUEUE_USE_ALTERNATIVE
    assert "Sin respuesta en 1 s: se usa la alternativa." in app.log_texts()
    assert [event["id"] for event in app.of_type("dialog_close")] == [dialog["id"]]
    assert not call.kwargs["cancel"].is_set()


def test_queue_choice_answer_before_the_deadline_wins(make, monkeypatch):
    fake_queue_deadline(monkeypatch, 1, expire=False)
    app = make(soulseek_queue_auto=1)
    call = started_call(app)
    thread, result = app.run_dialog(call.kwargs["on_queue_choice"], [queued_track()])
    dialog = app.wait_dialog("queue")

    assert app.controller.answer(dialog["id"], music_job.QUEUE_WAIT) == {"ok": True}
    thread.join(WAIT_SECONDS)

    assert result["value"] == music_job.QUEUE_WAIT
    assert not any("Sin respuesta" in text for text in app.log_texts())


def test_queue_choice_without_deadline_waits_for_the_answer(make):
    app = make(soulseek_queue_auto=0)
    call = started_call(app)
    thread, result = app.run_dialog(call.kwargs["on_queue_choice"], [queued_track()])
    dialog = app.wait_dialog("queue")
    assert dialog["data"]["auto_seconds"] == 0

    assert thread.is_alive()
    assert app.of_type("dialog_close") == []
    assert app.controller.answer(dialog["id"], music_job.QUEUE_WAIT) == {"ok": True}
    thread.join(WAIT_SECONDS)
    assert result["value"] == music_job.QUEUE_WAIT


def test_cancel_during_the_queue_countdown_keeps_the_wait_value(make, monkeypatch):
    fake_queue_deadline(monkeypatch, 1, expire=False)
    app = make(soulseek_queue_auto=1)
    call = started_call(app)
    thread, result = app.run_dialog(call.kwargs["on_queue_choice"], [queued_track()])
    app.wait_dialog("queue")

    app.controller.cancel()
    thread.join(WAIT_SECONDS)

    assert result["value"] == music_job.QUEUE_WAIT
    assert not any("Sin respuesta" in text for text in app.log_texts())


def test_queue_timeout_with_a_stale_job_closes_with_its_cancel_value(
    make, monkeypatch
):
    app = make(soulseek_queue_auto=1)
    fake_queue_deadline(
        monkeypatch, 1, expire=True, on_timeout=lambda: setattr(app.controller, "_job", None)
    )
    call = started_call(app)
    thread, result = app.run_dialog(call.kwargs["on_queue_choice"], [queued_track()])
    dialog = app.wait_dialog("queue")

    thread.join(WAIT_SECONDS)

    assert result["value"] == music_job.QUEUE_WAIT
    assert [event["id"] for event in app.of_type("dialog_close")] == [dialog["id"]]
    assert not any("Sin respuesta" in text for text in app.log_texts())


# --- Revisión ---------------------------------------------------------------------


def open_review(app, items):
    call = started_call(app)
    thread, result = app.run_dialog(call.kwargs["on_review"], items)
    return thread, result, app.wait_dialog("review")


def test_review_data_of_each_row(app):
    soulseek_match = match(
        "soulseek", user="vinylrip88", ext=".flac", duration=61.0, title="uno.flac"
    )
    items = [
        review_item(1, music_job.REVIEW_DOUBT, (match(), soulseek_match), preview="https://p"),
        review_item(2, music_job.REVIEW_MISSING, ()),
        review_item(3, music_job.REVIEW_FAILED, (match(),), detail="Too many files"),
        review_item(4, music_job.REVIEW_MISSING, (match(),)),
    ]
    _thread, _result, dialog = open_review(app, items)
    data = dialog["data"]
    assert data["header"] == "4 pistas necesitan revisión"
    assert data["skip_all_label"] == "Saltar todas"
    assert data["explanation"] == controller_module.REVIEW_EXPLANATION

    doubt, missing, failed, offered = data["items"]
    assert doubt["reason_label"] == "dudosa"
    assert doubt["selected"] == 0
    assert doubt["skip"] is False
    assert doubt["original_label"] == "▶ Original"
    assert doubt["original_enabled"] is True
    assert doubt["listen_label"] == "▶ Escuchar"
    assert doubt["matches"][0]["label"] == "YouTube · Uno — Artista · 1:06 (+6 s)"
    assert doubt["matches"][0]["listenable"] is True
    assert doubt["matches"][1]["label"] == "Soulseek · FLAC · 1:01 (+1 s) · vinylrip88"
    assert doubt["matches"][1]["listenable"] is False
    assert doubt["matches"][1]["listen_label"] == "Sin escucha"
    assert "uno.flac" in doubt["matches"][1]["note"]

    assert missing["reason_label"] == "no encontrada"
    assert missing["skip"] is True
    assert missing["selected"] is None
    assert missing["message"] == controller_module.REVIEW_NO_MATCHES
    assert missing["original_label"] == "Sin muestra"
    assert missing["original_enabled"] is False
    assert missing["link_hint"].startswith("Pega un enlace")

    assert failed["reason_label"] == "no se pudo bajar"
    assert failed["message"] == "Último error: Too many files"
    assert failed["selected"] == 0

    assert offered["skip"] is True
    assert offered["selected"] is None
    assert offered["link_hint"].startswith("Pega otro enlace")
    app.controller.cancel()


def test_review_with_one_row_uses_singular_and_without_ffplay_says_so(make):
    app = make(available=False)
    _thread, _result, dialog = open_review(app, [review_item(preview="https://p")])
    data = dialog["data"]
    assert data["header"] == "1 pista necesita revisión"
    assert data["skip_all_label"] == "Saltar"
    assert data["explanation"] == controller_module.REVIEW_EXPLANATION_NO_FFPLAY
    assert data["items"][0]["original_enabled"] is False
    assert data["items"][0]["listen_label"] == "Abrir página"
    app.controller.cancel()


def test_review_none_skips_all_and_does_not_cancel_the_job(app):
    thread, result, dialog = open_review(app, [review_item(1), review_item(2)])
    assert app.controller.answer(dialog["id"], None) == {"ok": True}
    thread.join(WAIT_SECONDS)
    assert result["value"] is None
    assert not app.jobs.calls[0].kwargs["cancel"].is_set()
    assert app.player.stops >= 1
    assert "Revisión: se saltan todas las pistas." in app.log_texts()


def test_review_none_with_one_row_says_so_in_singular(app):
    thread, _result, dialog = open_review(app, [review_item()])
    app.controller.answer(dialog["id"], None)
    thread.join(WAIT_SECONDS)
    assert "Revisión: se salta la pista." in app.log_texts()


def test_review_decisions_of_skips_candidates_and_counts(app):
    other = match("ytmusic")
    item_a = review_item(1, matches=(match(), other))
    item_b = review_item(2)
    thread, result, dialog = open_review(app, [item_a, item_b])
    value = [
        {"index": 1, "skip": False, "candidate": 1, "link": ""},
        {"index": 2, "skip": True, "candidate": 0, "link": ""},
    ]
    assert app.controller.answer(dialog["id"], value) == {"ok": True}
    thread.join(WAIT_SECONDS)
    assert result["value"] == [
        music_job.ReviewDecision(1, other.candidate),
        music_job.ReviewDecision(2, None),
    ]
    assert "Revisión: 1 para descargar, 1 saltada." in app.log_texts()


def test_review_row_without_choice_is_rejected(app):
    thread, _result, dialog = open_review(
        app, [review_item(1, music_job.REVIEW_MISSING, ())]
    )
    value = [{"index": 1, "skip": False, "candidate": None, "link": " "}]
    result = app.controller.answer(dialog["id"], value)
    assert result == {"error": controller_module.REVIEW_NO_CHOICE}
    assert app.of_type("dialog_update")[-1]["data"]["errors"] == [
        {"index": 1, "text": controller_module.REVIEW_NO_CHOICE}
    ]
    assert thread.is_alive()
    app.controller.cancel()


@pytest.mark.parametrize(
    "value",
    [
        "texto",
        [],
        [{"index": 1, "skip": False, "candidate": 7, "link": ""}],
        [{"index": 1, "skip": False, "candidate": True, "link": ""}],
    ],
)
def test_review_malformed_answer_is_rejected(app, value):
    thread, _result, dialog = open_review(app, [review_item(1)])
    assert "error" in app.controller.answer(dialog["id"], value)
    assert thread.is_alive()
    app.controller.cancel()


def test_review_checks_pasted_links_in_a_thread(app, monkeypatch):
    gate = threading.Event()
    pasted = candidate("manual", url="https://enlace")

    def from_url(url):
        gate.wait(WAIT_SECONDS)
        assert url == "https://enlace"
        return pasted

    monkeypatch.setattr(finder, "candidate_from_url", from_url)
    thread, result, dialog = open_review(app, [review_item(1)])
    value = [{"index": 1, "skip": False, "candidate": 0, "link": " https://enlace "}]
    assert app.controller.answer(dialog["id"], value) == {"ok": True}
    assert app.of_type("dialog_update")[-1]["data"] == {
        "checking": True,
        "summary": "Comprobando enlaces…",
    }
    assert thread.is_alive()
    assert "error" in app.controller.answer(dialog["id"], value)
    gate.set()
    thread.join(WAIT_SECONDS)
    assert result["value"] == [music_job.ReviewDecision(1, pasted)]


def test_review_link_error_marks_the_row_and_keeps_the_dialog(app, monkeypatch):
    def from_url(_url):
        raise ValueError("enlace roto")

    monkeypatch.setattr(finder, "candidate_from_url", from_url)
    thread, result, dialog = open_review(app, [review_item(1)])
    value = [{"index": 1, "skip": False, "candidate": 0, "link": "https://x"}]
    app.controller.answer(dialog["id"], value)
    wait_until(
        lambda: app.of_type("dialog_update")[-1]["data"].get("errors"),
        "no marcó el error",
    )
    update = app.of_type("dialog_update")[-1]["data"]
    assert update["checking"] is False
    assert update["errors"] == [{"index": 1, "text": "enlace roto"}]
    assert thread.is_alive()

    monkeypatch.setattr(finder, "candidate_from_url", lambda _url: match().candidate)
    assert app.controller.answer(dialog["id"], value) == {"ok": True}
    thread.join(WAIT_SECONDS)
    assert result["value"] == [music_job.ReviewDecision(1, match().candidate)]


def test_link_checked_after_cancel_is_discarded(app, monkeypatch):
    gate = threading.Event()
    done = threading.Event()

    def from_url(_url):
        gate.wait(WAIT_SECONDS)
        done.set()
        return match().candidate

    monkeypatch.setattr(finder, "candidate_from_url", from_url)
    thread, result, dialog = open_review(app, [review_item(1)])
    value = [{"index": 1, "skip": False, "candidate": 0, "link": "https://x"}]
    app.controller.answer(dialog["id"], value)
    app.controller.cancel()
    thread.join(WAIT_SECONDS)
    assert result["value"] is None
    closes = len(app.of_type("dialog_close"))
    gate.set()
    done.wait(WAIT_SECONDS)
    time.sleep(0.02)
    assert len(app.of_type("dialog_close")) == closes


def test_play_original_and_choice_use_the_right_url(app):
    item = review_item(
        1,
        matches=(match(url="https://pagina"), match(stream_url="https://directo")),
        preview="https://muestra",
    )
    _thread, _result, _dialog = open_review(app, [item])
    assert app.controller.play("original", 1, None) == {"ok": True}
    assert app.player.plays[-1] == ("1:original", "https://muestra", True)
    assert app.controller.play("choice", 1, 0) == {"ok": True}
    assert app.player.plays[-1] == ("1:choice", "https://pagina", False)
    app.controller.stop_player()
    assert app.controller.play("choice", 1, 1) == {"ok": True}
    assert app.player.plays[-1] == ("1:choice", "https://directo", True)
    app.controller.cancel()


def test_play_twice_stops_what_sounds(app):
    _thread, _result, _dialog = open_review(app, [review_item(1, preview="https://m")])
    app.controller.play("original", 1, None)
    stops = app.player.stops
    assert app.controller.play("original", 1, None) == {"ok": True}
    assert app.player.stops == stops + 1
    assert app.player.current == ""
    assert len(app.player.plays) == 1
    app.controller.cancel()


def test_play_pasted_link_goes_through_yt_dlp(app):
    _thread, _result, _dialog = open_review(app, [review_item(1)])
    assert app.controller.play("link", 1, " https://pegado ") == {"ok": True}
    assert app.player.plays[-1] == ("1:choice", "https://pegado", False)
    app.controller.cancel()


def test_play_rejects_what_cannot_be_heard(app):
    item = review_item(1, matches=(match("soulseek", user="u"),))
    _thread, _result, _dialog = open_review(app, [item])
    assert "error" in app.controller.play("choice", 1, 0)
    assert "error" in app.controller.play("original", 1, None)
    assert "error" in app.controller.play("choice", 1, 9)
    assert "error" in app.controller.play("choice", 7, 0)
    assert "error" in app.controller.play("otro", 1, 0)
    assert "error" in app.controller.play("link", 1, "  ")
    assert app.player.plays == []
    app.controller.cancel()


def test_play_without_a_review_is_an_error(app):
    assert "error" in app.controller.play("original", 1, None)


def test_without_ffplay_listen_opens_the_page(make, monkeypatch):
    opened = []
    monkeypatch.setattr(controller_module.webbrowser, "open", opened.append)
    app = make(available=False)
    _thread, _result, _dialog = open_review(app, [review_item(1, preview="https://m")])
    assert app.controller.play("choice", 1, 0) == {"ok": True}
    assert opened == ["https://youtube.test/a"]
    assert "error" in app.controller.play("original", 1, None)
    assert app.player.plays == []
    app.controller.cancel()


def test_player_state_reaches_the_open_review(app):
    _thread, _result, dialog = open_review(app, [review_item(1, preview="https://m")])
    controller = app.controller
    controller.on_player_state("1:original", "loading", "")
    assert app.of_type("dialog_update")[-1] == {
        "type": "dialog_update",
        "id": dialog["id"],
        "data": {
            "player": {
                "track_index": 1,
                "kind": "original",
                "state": "loading",
                "label": "Cargando…",
                "error": "",
            }
        },
    }
    controller.on_player_state("1:choice", "playing", "")
    assert app.of_type("dialog_update")[-1]["data"]["player"]["label"] == "■ Parar"
    controller.on_player_state("1:choice", "error", "sin audio")
    player = app.of_type("dialog_update")[-1]["data"]["player"]
    assert player["label"] == "▶ Escuchar"
    assert player["error"] == "sin audio"
    controller.on_player_state("1:original", "stopped", "")
    assert app.of_type("dialog_update")[-1]["data"]["player"]["label"] == "▶ Original"
    count = len(app.of_type("dialog_update"))
    controller.on_player_state("9:choice", "playing", "")
    controller.on_player_state("mal", "playing", "")
    assert len(app.of_type("dialog_update")) == count
    app.controller.cancel()


def test_player_state_without_a_review_is_ignored(app):
    app.controller.on_player_state("1:choice", "playing", "")
    assert not app.of_type("dialog_update")


def test_stop_player_stops(app):
    assert app.controller.stop_player() == {"ok": True}
    assert app.player.stops == 1


# --- Probar la cuenta de Soulseek -------------------------------------------------


@pytest.fixture
def probe(monkeypatch):
    class Probe:
        gate = threading.Event()
        error = None
        settings = []

    state = Probe()
    state.gate = threading.Event()
    state.settings = []

    def test_account(settings):
        state.settings.append(settings)
        state.gate.wait(WAIT_SECONDS)
        if state.error is not None:
            raise state.error

    monkeypatch.setattr(soulseek, "test_account", test_account)
    yield state
    state.gate.set()


@pytest.fixture
def account_app(make):
    return make(soulseek_user="usuario", soulseek_password=PASSWORD)


def test_probe_reports_connected(account_app, probe):
    app = account_app
    assert app.controller.test_soulseek() == {"ok": True}
    assert app.of_type("soulseek_test")[-1]["state"] == "busy"
    assert app.of_type("soulseek_test")[-1]["text"] == "Probando…"
    assert app.of_type("soulseek_test")[-1]["enabled"] is False
    probe.gate.set()
    wait_until(lambda: app.of_type("soulseek_test")[-1]["state"] == "ok", "sin resultado")
    event = app.of_type("soulseek_test")[-1]
    assert event["text"] == "✓ Conectado como usuario."
    assert event["enabled"] is True
    assert probe.settings[0].user == "usuario"
    assert app.config_path.exists()


def test_probe_reports_an_error_in_the_log_too(account_app, probe):
    app = account_app
    probe.error = soulseek.SoulseekError("usuario o contraseña incorrectos.")
    app.controller.test_soulseek()
    probe.gate.set()
    wait_until(lambda: app.of_type("soulseek_test")[-1]["state"] == "error", "sin error")
    assert app.of_type("soulseek_test")[-1]["text"] == (
        "✗ Error: usuario o contraseña incorrectos."
    )
    assert "Soulseek: usuario o contraseña incorrectos." in app.log_texts()
    assert app.logs()[-1]["source"] == "soulseek"


def test_probe_with_a_job_running_is_blocked(account_app, probe):
    app = account_app
    started_call(app)
    assert app.of_type("soulseek_test")[-1]["enabled"] is False
    assert app.controller.test_soulseek() == {"error": controller_module.PROBE_BLOCKED_BY_JOB}
    assert probe.settings == []


def test_probe_button_comes_back_when_the_job_ends(account_app):
    app = account_app
    assert app.controller.ready()["soulseek_test"]["enabled"] is True
    started_call(app).finish()
    app.wait_state("finished")
    assert app.of_type("soulseek_test")[-1]["enabled"] is True


def test_probe_without_account_does_not_start(app, probe):
    assert app.controller.ready()["soulseek_test"]["enabled"] is False
    assert "error" in app.controller.test_soulseek()
    assert probe.settings == []


def test_second_probe_while_probing_is_rejected(account_app, probe):
    app = account_app
    app.controller.test_soulseek()
    assert "error" in app.controller.test_soulseek()
    assert len(probe.settings) == 1


def test_download_while_probing_warns_without_starting(account_app, probe):
    app = account_app
    app.controller.test_soulseek()
    result = app.controller.submit(SPOTIFY_URL)
    assert result == {"error": controller_module.PROBE_BLOCKS_START}
    assert app.logs()[-1]["text"] == controller_module.PROBE_BLOCKS_START
    assert app.logs()[-1]["level"] == "warn"
    assert not app.jobs.calls
    assert app.last_state()["state"] == "idle"


def test_changing_the_account_discards_the_running_probe(account_app, probe):
    app = account_app
    app.controller.test_soulseek()
    app.controller.set_option("soulseek_user", "otra")
    event = app.of_type("soulseek_test")[-1]
    assert event["state"] == "idle"
    assert event["text"] == "Sin probar"
    count = len(app.of_type("soulseek_test"))
    probe.gate.set()
    time.sleep(0.05)
    assert len(app.of_type("soulseek_test")) == count


def test_setting_the_same_account_keeps_the_result(account_app, probe):
    app = account_app
    probe.gate.set()
    app.controller.test_soulseek()
    wait_until(lambda: app.of_type("soulseek_test")[-1]["state"] == "ok", "sin resultado")
    app.controller.set_option("soulseek_user", "usuario")
    assert app.of_type("soulseek_test")[-1]["state"] == "ok"


def test_unexpected_probe_failure_does_not_stay_in_probing(account_app, probe):
    app = account_app
    probe.error = RuntimeError("raro")
    probe.gate.set()
    app.controller.test_soulseek()
    wait_until(lambda: app.of_type("soulseek_test")[-1]["state"] == "error", "sin error")
    assert app.of_type("soulseek_test")[-1]["text"] == "✗ Error: raro"


# --- Contraseña -------------------------------------------------------------------


def all_text(events):
    return repr(events)


def test_password_never_appears_in_any_event(account_app, probe, tmp_path):
    app = account_app
    app.controller.set_option("soulseek_password", PASSWORD + "x")
    app.controller.set_option("soulseek_password", PASSWORD)
    probe.error = soulseek.SoulseekError(f"rechazada {PASSWORD}")
    probe.gate.set()
    app.controller.test_soulseek()
    wait_until(lambda: app.of_type("soulseek_test")[-1]["state"] == "error", "sin error")

    call = started_call(app)
    call.kwargs["on_notice"](f"aviso con {PASSWORD}")
    call.kwargs["on_warning"](f"advertencia con {PASSWORD}")
    call.kwargs["on_track"](
        TrackUpdate(0, 1, "U", "A", PHASE_FAILED, error=f"fallo {PASSWORD}")
    )
    call.kwargs["on_source"](SourceUpdate("soulseek", "desactivada", 1, 0, PASSWORD))
    app.run_dialog(
        call.kwargs["on_queue_choice"],
        [music_job.QueuedTrack(1, PASSWORD, "u", 1, 1, match())],
    )
    app.wait_dialog("queue")
    app.controller.answer(app.of_type("dialog")[-1]["id"], music_job.QUEUE_WAIT)
    call.finish(error=pipeline.JobError(f"fallo final {PASSWORD}"))
    app.wait_state("failed")

    assert app.of_type("log")
    assert PASSWORD not in all_text(app.events)
    assert any(controller_module.PASSWORD_MASK in text for text in app.log_texts())


def test_password_never_appears_in_the_copied_log(account_app):
    app = account_app
    call = started_call(app)
    call.kwargs["on_notice"](f"aviso con {PASSWORD}")
    app.controller.copy_log()
    assert PASSWORD not in app.dialogs.copied[-1]


def test_snapshot_only_has_the_password_in_its_option(account_app):
    app = account_app
    call = started_call(app)
    call.kwargs["on_notice"](f"aviso con {PASSWORD}")
    snapshot = app.controller.ready()
    assert snapshot["options"]["soulseek_password"] == PASSWORD
    snapshot["options"]["soulseek_password"] = ""
    assert PASSWORD not in all_text(snapshot)


def test_bad_password_option_does_not_echo_its_value(app):
    result = app.controller.set_option("soulseek_password", 12345)
    assert "12345" not in result["error"]


# --- Instantánea ------------------------------------------------------------------


def test_ready_when_idle(app):
    snapshot = app.controller.ready()
    assert snapshot["state"] == {
        "state": "idle",
        "tab": "video",
        "queue": [],
        "elapsed": 0.0,
    }
    assert snapshot["options"]["output_dir"] == str(app.config.output_dir)
    assert snapshot["options"]["tab"] == "video"
    assert snapshot["options"]["video_quality"] == "max"
    assert snapshot["options"]["subtitles"] is False
    assert snapshot["options"]["subtitle_langs"] == "es,en"
    assert snapshot["options"]["audio_format"] == "mp3"
    assert snapshot["options"]["trim_from"] == ""
    assert snapshot["options"]["trim_to"] == ""
    assert snapshot["options"]["log_lines"] == 0
    assert snapshot["urls"] == {"video": "", "audio": ""}
    assert snapshot["job"] is None
    assert snapshot["tracks"] == []
    assert snapshot["dialogs"] == []
    assert snapshot["log"][0]["text"] == "Pega un enlace y pulsa Descargar."
    assert {"value": "max", "label": "Máximo"} in snapshot["choices"]["bitrates"]
    assert {"value": "flac", "label": "Solo FLAC"} in snapshot["choices"]["qualities"]
    assert [row["source"] for row in snapshot["sources"]["rows"]] == list(
        app.config.source_order
    )
    assert snapshot["log_limit"] == controller_module.LOG_MAX_LINES


def test_ready_with_a_job_running_has_rows_and_open_dialog(app, tmp_path):
    call = started_call(app)
    call.kwargs["on_track"](TrackUpdate(1, 2, "Dos", "A", PHASE_DOWNLOADING, total=9))
    call.kwargs["on_track"](TrackUpdate(0, 1, "Uno", "A", PHASE_PENDING))
    call.kwargs["on_source"](SourceUpdate("soulseek", SOURCE_TRYING, 2, 0))
    call.on_progress(pipeline.JobProgress("download", 0.5, 1.0, 1.0, "", 0.0))
    app.run_dialog(call.kwargs["on_confirm"], proposal_album(tmp_path))
    dialog = app.wait_dialog("album")
    app.controller.answer(dialog["id"], {"artist": "", "album": "", "year": ""})

    snapshot = app.controller.ready()
    assert snapshot["state"]["state"] == "running"
    assert snapshot["job"]["kind"] == "music"
    assert [row["index"] for row in snapshot["tracks"]] == [0, 1]
    assert snapshot["source_states"][0]["source"] == "soulseek"
    assert snapshot["progress"]["fraction"] == 0.5
    assert snapshot["dialogs"][0]["id"] == dialog["id"]
    assert snapshot["dialogs"][0]["data"]["error"] == controller_module.ALBUM_ERROR_ARTIST
    app.controller.cancel()


def test_new_job_forgets_the_rows_of_the_previous_one(app):
    call = started_call(app)
    call.kwargs["on_track"](TrackUpdate(0, 1, "Uno", "A", PHASE_DONE))
    call.finish()
    app.wait_state("finished")
    assert app.controller.ready()["summary"] is not None
    started_call(app)
    snapshot = app.controller.ready()
    assert snapshot["tracks"] == []
    assert snapshot["summary"] is None


def test_callback_of_a_finished_job_does_not_touch_the_new_one(app):
    old = started_call(app)
    old.finish()
    app.wait_state("finished")
    started_call(app)
    old.kwargs["on_track"](TrackUpdate(0, 1, "Viejo", "A", PHASE_DONE))
    assert app.controller.ready()["tracks"] == []


def confirmed_album_call(app, tmp_path):
    """Trabajo con la confirmación ya respondida: un álbum de dos pistas."""
    call = started_call(app)
    thread, _result = app.run_dialog(call.kwargs["on_confirm"], proposal_album(tmp_path))
    dialog = app.wait_dialog("album")
    app.controller.answer(dialog["id"], {"artist": "A", "album": "D", "year": ""})
    thread.join(WAIT_SECONDS)
    return call


def test_with_missing_tracks_the_taskbar_is_not_full_nor_green(app, tmp_path):
    call = confirmed_album_call(app, tmp_path)
    call.finish(result=[app.jobs.default_file()])
    app.wait_state("finished")
    assert ("state", "warning") in app.taskbar.calls
    assert ("value", 0.5) in app.taskbar.calls
    assert ("state", "done") not in app.taskbar.calls
    assert ("value", 1.0) not in app.taskbar.calls


def test_missing_counts_total_minus_done_without_any_failed_row(app, tmp_path):
    call = confirmed_album_call(app, tmp_path)
    call.finish(result=[app.jobs.default_file()])
    app.wait_state("finished")
    summary = app.of_type("summary")[-1]
    assert summary["text"] == "incompleto, faltan 1"
    assert "terminado" not in summary["text"]
    assert summary["failed"] == [
        {
            "number": 0,
            "title": controller_module.UNKNOWN_TRACK_TITLE,
            "phase": PHASE_FAILED,
            "source": "",
            "reason": controller_module.FAILED_NO_REASON,
        }
    ]
    assert app.logs()[-1]["level"] == "warn"


def test_missing_uses_the_row_of_a_track_that_did_not_finish(app, tmp_path):
    call = confirmed_album_call(app, tmp_path)
    call.kwargs["on_track"](TrackUpdate(1, 2, "Dos", "A", PHASE_FOUND, error="sin datos"))
    call.finish(result=[app.jobs.default_file()])
    app.wait_state("finished")
    failed = app.of_type("summary")[-1]["failed"]
    assert [(m["number"], m["title"], m["phase"], m["reason"]) for m in failed] == [
        (2, "Dos", PHASE_FOUND, "sin datos")
    ]


def test_missing_adds_failed_rows_and_tracks_without_a_row(app, tmp_path):
    call = confirmed_album_call(app, tmp_path)
    call.kwargs["on_track"](TrackUpdate(1, 2, "Dos", "A", PHASE_FAILED, error="sin datos"))
    call.finish(result=[])
    app.wait_state("finished")
    summary = app.of_type("summary")[-1]
    assert summary["text"] == "incompleto, faltan 2"
    assert [m["title"] for m in summary["failed"]] == [
        "Dos",
        controller_module.UNKNOWN_TRACK_TITLE,
    ]


def test_complete_album_ignores_rows_left_in_a_middle_phase(app, tmp_path):
    call = confirmed_album_call(app, tmp_path)
    call.kwargs["on_track"](TrackUpdate(1, 2, "Dos", "A", PHASE_FOUND))
    one = app.jobs.default_file()
    call.finish(result=[one, one])
    app.wait_state("finished")
    summary = app.of_type("summary")[-1]
    assert summary["text"] == "terminado"
    assert summary["failed"] == []
    assert ("state", "done") in app.taskbar.calls
    assert ("value", 1.0) in app.taskbar.calls


@pytest.mark.parametrize(
    "error",
    [pipeline.JobError(f"sin acceso con {PASSWORD}"), ValueError(f"raro {PASSWORD}")],
)
def test_job_password_is_masked_in_the_failure_after_leaving_the_job(account_app, error):
    app = account_app
    call = started_call(app)
    app.controller.set_option("soulseek_password", "otra-clave")
    call.finish(error=error)
    app.wait_state("failed")
    assert not any(PASSWORD in text for text in app.log_texts())
    assert any(controller_module.PASSWORD_MASK in text for text in app.log_texts())


def test_job_password_is_masked_in_what_stays_stored_after_the_job(account_app, tmp_path):
    app = account_app
    call = confirmed_album_call(app, tmp_path)
    app.controller.set_option("soulseek_password", "otra-clave")
    call.kwargs["on_track"](
        TrackUpdate(1, 2, "Dos", "A", PHASE_FAILED, error=f"mal {PASSWORD}")
    )
    call.on_progress(pipeline.JobProgress("download", 0.3, 1.0, 1.0, f"va {PASSWORD}", 0.0))
    call.finish(result=[app.jobs.default_file()])
    app.wait_state("finished")
    snapshot = json.dumps(app.controller.ready(), ensure_ascii=False, default=str)
    assert PASSWORD not in snapshot
    assert PASSWORD not in json.dumps(app.of_type("summary"), ensure_ascii=False)


@pytest.mark.parametrize("password", ["a", "ab"])
def test_a_very_short_password_does_not_replace_loose_letters(make, password):
    app = make(soulseek_user="usuario", soulseek_password=password)
    call = started_call(app)
    call.finish(error=pipeline.JobError("ab cab"))
    app.wait_state("failed")
    assert "Error: ab cab" in app.log_texts()


def test_a_password_of_three_characters_is_masked(make):
    app = make(soulseek_user="usuario", soulseek_password="abc")
    call = started_call(app)
    call.finish(error=pipeline.JobError("con abc"))
    app.wait_state("failed")
    assert f"Error: con {controller_module.PASSWORD_MASK}" in app.log_texts()


@pytest.mark.parametrize(
    "link",
    ["file:///C:/Windows/notepad.exe", "javascript:alert(1)", "ftp://x.test/a", "https:sin-host", "http://[roto"],
)
def test_without_ffplay_only_http_or_https_reach_the_browser(make, monkeypatch, link):
    opened = []
    monkeypatch.setattr(controller_module.webbrowser, "open", opened.append)
    app = make(available=False)
    _thread, _result, _dialog = open_review(app, [review_item(1)])
    assert "error" in app.controller.play("link", 1, link)
    assert opened == []
    app.controller.cancel()


def test_without_ffplay_a_pasted_https_link_opens(make, monkeypatch):
    opened = []
    monkeypatch.setattr(controller_module.webbrowser, "open", opened.append)
    app = make(available=False)
    _thread, _result, _dialog = open_review(app, [review_item(1)])
    assert app.controller.play("link", 1, "HTTPS://x.test/a") == {"ok": True}
    assert opened == ["HTTPS://x.test/a"]
    app.controller.cancel()


def test_close_does_not_wait_forever_for_a_job_that_ignores_cancel(app, jobs, monkeypatch, caplog):
    monkeypatch.setattr(controller_module, "JOB_STOP_SECONDS", 0.01)
    jobs.script = lambda call: call.release.wait(WAIT_SECONDS) and [jobs.default_file()]
    call = started_call(app)
    app.controller.close()
    assert "no terminó" in caplog.text
    call.release.set()


def test_resend_dialogs_emits_the_open_ones_again(app, tmp_path):
    call = started_call(app)
    thread, _result = app.run_dialog(call.kwargs["on_confirm"], proposal_album(tmp_path))
    dialog = app.wait_dialog("album")
    assert app.controller.resend_dialogs() == {"ok": True}
    assert app.of_type("dialog")[-1] == dialog
    assert len(app.of_type("dialog")) == 2
    app.controller.answer(dialog["id"], {"artist": "A", "album": "D", "year": ""})
    thread.join(WAIT_SECONDS)
    app.controller.resend_dialogs()
    assert len(app.of_type("dialog")) == 2


# --- sesiones -----------------------------------------------------------------


def test_cookies_of_the_site_reach_the_job(make):
    from joseante.cookies import CookieRecord

    app = make()
    app.dialogs.cookie_records = [
        CookieRecord(".youtube.com", "/", True, 0, "SID", "abc")
    ]
    call = started_call(app, YOUTUBE_URL)

    assert app.dialogs.cookie_urls == ["https://www.youtube.com"]
    assert call.request.cookie_source.kind == "file"
    assert call.request.cookie_source.value.endswith("cookies.txt")


def test_login_failure_emits_a_summary_with_the_site(make):
    app = make()
    call = started_call(app, YOUTUBE_URL)
    call.finish(error=pipeline.JobError("Sign in to confirm you're not a bot"))
    app.wait_state("failed")

    summary = app.of_type("summary")[-1]
    assert summary["login"] == "youtube"


def test_closing_the_login_window_relaunches_the_url(make):
    from joseante.cookies import CookieRecord

    app = make()
    call = started_call(app, YOUTUBE_URL)
    call.finish(error=pipeline.JobError("Sign in to confirm you're not a bot"))
    app.wait_state("failed")
    before = len(app.jobs.calls)

    assert app.controller.login("youtube") == {"ok": True}
    assert app.dialogs.logins[-1][1] == "YouTube"
    app.dialogs.cookie_records = [
        CookieRecord(".youtube.com", "/", True, 0, "SID", "abc")
    ]
    app.dialogs.on_closed()

    app.wait_call(before + 1)
    assert app.jobs.calls[-1].request.url == YOUTUBE_URL


def test_cookies_are_read_without_the_controller_lock(make):
    app = make()
    held = []

    def cookies(urls):
        held.append(app.controller._lock._is_owned())
        return []

    app.dialogs.cookies = cookies

    app.controller.ready()
    started_call(app, YOUTUBE_URL)

    assert held
    assert not any(held)


def test_closing_the_login_window_keeps_scope_and_trim(make):
    from joseante.cookies import CookieRecord

    app = make()
    app.controller.set_option("trim_from", "1:20")
    app.controller.set_option("trim_to", "3:45")
    call = started_call(app, YOUTUBE_URL)
    call.finish(error=pipeline.JobError("Sign in to confirm you're not a bot"))
    app.wait_state("failed")
    before = len(app.jobs.calls)

    assert app.controller.login("youtube") == {"ok": True}
    app.dialogs.cookie_records = [
        CookieRecord(".youtube.com", "/", True, 0, "SID", "abc")
    ]
    app.dialogs.on_closed()

    app.wait_call(before + 1)
    request = app.jobs.calls[-1].request
    assert request.url == YOUTUBE_URL
    assert request.section_from == "1:20"
    assert request.section_to == "3:45"


def test_login_close_does_not_start_another_job_while_one_runs(make):
    app = make()
    call = started_call(app, YOUTUBE_URL)
    call.finish(error=pipeline.JobError("Sign in to confirm you're not a bot"))
    app.wait_state("failed")
    assert app.controller.login("youtube") == {"ok": True}
    app.dialogs.cookie_records = [
        CookieRecord(".youtube.com", "/", True, 0, "SID", "abc")
    ]
    started_call(app, "https://www.youtube.com/watch?v=otro")
    before = len(app.jobs.calls)

    app.dialogs.on_closed()
    wait_until(lambda: bool(app.controller._pending))

    assert len(app.jobs.calls) == before


def test_cookie_read_errors_are_logged(make):
    app = make()

    def cookies(urls):
        raise OSError("ventana cerrada")

    app.dialogs.cookies = cookies
    started_call(app, YOUTUBE_URL)

    assert any(
        "No se pudieron leer las cookies" in text for text in app.log_texts()
    )


def test_second_login_window_is_not_opened(make):
    app = make()

    assert app.controller.login("youtube") == {"ok": True}
    assert app.controller.login("youtube") == {"ok": True}

    assert len(app.dialogs.logins) == 1
    assert any(
        "Ya hay una ventana de inicio de sesión abierta" in text
        for text in app.log_texts()
    )


def test_logout_forgets_the_site(make):
    app = make()

    assert app.controller.logout("youtube") == {"ok": True}

    assert app.dialogs.logouts == [["https://www.youtube.com"]]


# --- reintentar pistas a mano -------------------------------------------------


def remember_music(app, tmp_path, *, cover=None):
    """Deja en el controller el último trabajo de música, como tras confirmarlo."""
    from types import SimpleNamespace

    track = ReleaseTrack("Uno", "Artista", 1, 60.0)
    fetched = Release(
        "spotify", "album", SPOTIFY_URL, "Disco", "Artista", "2022", "", (track,)
    )
    request = music_job.MusicRequest(
        url=SPOTIFY_URL,
        output_dir=tmp_path / "out",
        cookie_source=CookieSource("none", ""),
    )
    app.controller._remember_music(
        SimpleNamespace(request=request, service="spotify", title="Disco"),
        fetched,
        ReleaseChoice("Artista", "Disco", "2022"),
        cover,
    )
    return fetched, request


def failed_row(index=0, phase=PHASE_FAILED):
    return {
        "index": index,
        "number": index + 1,
        "title": f"T{index}",
        "artist": "Artista",
        "phase": phase,
        "source": "soundcloud",
        "error": "DRM",
    }


def test_retry_track_rejects_bad_index_mode_and_row(app, tmp_path):
    controller = app.controller
    assert "error" in controller.retry_track(True, "all")
    assert "error" in controller.retry_track("0", "all")
    assert "error" in controller.retry_track(3, "all")
    remember_music(app, tmp_path)
    controller._tracks[0] = failed_row(0, PHASE_DONE)
    assert controller.retry_track(0, "all") == {
        "error": "Esa pista no está fallida, saltada ni cancelada."
    }
    controller._tracks[0] = failed_row()
    assert "error" in controller.retry_track(0, "otro")


def test_retry_track_soulseek_without_account_explains_where(app, tmp_path):
    remember_music(app, tmp_path)
    app.controller._tracks[0] = failed_row()

    assert app.controller.retry_track(0, "soulseek") == {
        "error": "Configura la cuenta de Soulseek en la pestaña Spotify"
    }


def test_retry_track_runs_with_the_same_release_choice_and_folder(
    app, tmp_path, monkeypatch,
):
    fetched, request = remember_music(app, tmp_path)
    app.controller._tracks[0] = failed_row()
    calls = []

    def fake_retry(retry, on_progress, **kwargs):
        calls.append(retry)
        return [request.output_dir / "Artista - 2022 - Disco" / "01 - Artista - Uno.flac"]

    monkeypatch.setattr(music_job, "run_music_retry", fake_retry)

    assert app.controller.retry_track(0, "all") == {"ok": True}
    wait_until(lambda: calls, "el reintento no arrancó")

    retry = calls[0]
    assert retry.release is fetched
    assert retry.choice == ReleaseChoice("Artista", "Disco", "2022")
    assert retry.destination == request.output_dir / "Artista - 2022 - Disco"
    assert retry.tracks[0].index == 1
    assert retry.tracks[0].mode == music_job.RETRY_ALL


def test_retry_track_with_link_uses_candidate_from_url(app, tmp_path, monkeypatch):
    remember_music(app, tmp_path)
    app.controller._tracks[0] = failed_row()
    candidate = Candidate("manual", "https://ejemplo/uno", "", "", 0.0)
    monkeypatch.setattr(finder, "candidate_from_url", lambda link: candidate)
    calls = []

    def fake_retry(retry, on_progress, **kwargs):
        calls.append(retry)
        return []

    monkeypatch.setattr(music_job, "run_music_retry", fake_retry)

    assert app.controller.retry_track(0, "link", "https://ejemplo/uno") == {"ok": True}
    wait_until(lambda: calls, "el reintento no arrancó")

    assert calls[0].tracks[0].candidate is candidate
    assert calls[0].tracks[0].mode == music_job.RETRY_LINK


def test_several_retries_are_queued_one_after_another(app, tmp_path, monkeypatch):
    remember_music(app, tmp_path)
    app.controller._tracks[0] = failed_row(0)
    app.controller._tracks[1] = failed_row(1)
    calls = []
    first = threading.Event()
    release_first = threading.Event()

    def fake_retry(retry, on_progress, **kwargs):
        calls.append(retry)
        if len(calls) == 1:
            first.set()
            release_first.wait(WAIT_SECONDS)
        return []

    monkeypatch.setattr(music_job, "run_music_retry", fake_retry)

    app.controller.retry_track(0, "all")
    app.controller.retry_track(1, "all")
    assert first.wait(WAIT_SECONDS), "el primer reintento no arrancó"
    assert len(calls) == 1
    release_first.set()
    wait_until(lambda: len(calls) == 2, "el segundo reintento no arrancó")
    assert [retry.tracks[0].index for retry in calls] == [1, 2]


def test_last_music_is_cleared_on_start_and_set_for_a_song(app, tmp_path):
    remember_music(app, tmp_path)
    app.controller._launch(SPOTIFY_URL, "spotify")
    assert app.controller._last_music is None

    track = ReleaseTrack("Título", "Artista", 1, 60.0)
    song = Release(
        "spotify", "track", SPOTIFY_URL, "", "Artista", "2021", "", (track,)
    )
    choice = ReleaseChoice("Artista", "", "2021")
    app.controller._remember_release(app.controller._job, song, choice)

    last = app.controller._last_music
    assert last["release"] is song
    assert last["choice"] == choice
    assert last["destination"] == app.config.output_dir
    assert last["in_collection"] is False


def test_retry_waits_for_the_running_job(app, tmp_path, monkeypatch):
    call = started_call(app)
    remember_music(app, tmp_path)
    app.controller._tracks[0] = failed_row()
    calls = []

    def fake_retry(retry, on_progress, **kwargs):
        calls.append(retry)
        return []

    monkeypatch.setattr(music_job, "run_music_retry", fake_retry)

    assert app.controller.retry_track(0, "all") == {"ok": True}
    time.sleep(0.1)
    assert calls == []

    call.finish([])
    wait_until(lambda: calls, "el reintento no arrancó al acabar el trabajo")


def test_retry_summary_uses_the_renamed_flac_folder(app, tmp_path, monkeypatch):
    request = remember_music(app, tmp_path)[1]
    app.controller._tracks[0] = failed_row()
    final_folder = request.output_dir / "Artista - 2022 - Disco [FLAC]"

    def fake_retry(retry, on_progress, **kwargs):
        return [final_folder / "01 - Artista - Uno.flac"]

    monkeypatch.setattr(music_job, "run_music_retry", fake_retry)

    app.controller.retry_track(0, "all")
    wait_until(
        lambda: any(
            event.get("type") == "summary"
            and event.get("folder") == str(final_folder)
            for event in app.events
        ),
        "el resumen no usó la carpeta renombrada",
    )


def test_retry_renaming_folder_retargets_rows_that_were_not_retried(
    app, tmp_path, monkeypatch
):
    request = remember_music(app, tmp_path)[1]
    old_folder = request.output_dir / "Artista - 2022 - Disco"
    final_folder = request.output_dir / "Artista - 2022 - Disco [FLAC]"
    old_file = old_folder / "02 - Artista - Dos.flac"
    new_file = final_folder / "02 - Artista - Dos.flac"
    app.controller._tracks[0] = failed_row()
    app.controller._tracks[1] = {
        **failed_row(1, PHASE_DONE),
        "error": "",
        "path": str(old_file),
    }

    def fake_retry(retry, on_progress, **kwargs):
        return [final_folder / "01 - Artista - Uno.flac"]

    monkeypatch.setattr(music_job, "run_music_retry", fake_retry)

    app.controller.retry_track(0, "all")
    wait_until(
        lambda: any(
            event.get("type") == "track"
            and event.get("index") == 1
            and event.get("path") == str(new_file)
            for event in app.events
        ),
        "la fila lista no se movió a la carpeta nueva",
    )

    assert app.controller._tracks[1]["path"] == str(new_file)


def test_missing_encoder_is_announced_once_per_session(make, monkeypatch):
    monkeypatch.setattr(encoders, "cached", lambda ffmpeg="ffmpeg": None)
    app = make()
    for count in (1, 2):
        app.controller.submit(YOUTUBE_URL)
        app.wait_call(count).finish()
        wait_until(lambda: app.controller._job is None, "el trabajo no terminó")
    notices = [text for text in app.log_texts() if text == controller_module.NO_ENCODER_NOTICE]
    assert len(notices) == 1


# --- Primera ejecución ------------------------------------------------------------


def test_first_run_ready_includes_the_welcome_dialog(make):
    """Con first_run_done=false, ready() trae la bienvenida."""
    app = make(first_run_done=False)

    snapshot = app.controller.ready()
    welcome = next(d for d in snapshot["dialogs"] if d["kind"] == "welcome")

    assert welcome["data"]["output_dir"] == str(app.config.output_dir)
    assert welcome["data"]["bookmarklet"] == controller_module.protocol.BOOKMARKLET
    assert welcome["data"]["tools"]["state"] == "installing"


def test_empezar_saves_first_run_done_and_does_not_show_it_again(make, tmp_path):
    """«Empezar» guarda true y la bienvenida no vuelve a salir."""
    app = make(first_run_done=False)
    welcome = app.wait_dialog("welcome")
    folder = tmp_path / "nueva"

    app.controller.answer(welcome["id"], {"output_dir": str(folder)})

    assert app.config.first_run_done is True
    assert app.config.output_dir == folder
    assert [d for d in app.controller.ready()["dialogs"] if d["kind"] == "welcome"] == []
    saved = load_config(app.config_path)
    assert saved.first_run_done is True
    assert saved.output_dir == folder


def test_show_welcome_reopens_it_from_the_shortcuts(make):
    app = make()
    assert app.of_type("dialog") == []

    app.controller.show_welcome()

    assert app.wait_dialog("welcome")["kind"] == "welcome"


def test_activate_bookmark_registers_and_returns_the_readme_code(make, monkeypatch):
    """Activar el marcador registra y devuelve el texto."""
    app = make()
    calls = []
    monkeypatch.setattr(
        controller_module.protocol,
        "register",
        lambda executable, extra_args=(): calls.append((executable, tuple(extra_args))),
    )

    result = app.controller.activate_bookmark()

    assert calls
    assert result == {"bookmarklet": controller_module.protocol.BOOKMARKLET}


def test_tools_finished_with_nothing_to_install_says_they_are_ready(make):
    app = make(first_run_done=False)
    welcome = app.wait_dialog("welcome")

    app.controller.tools_finished(True, ())

    event = app.of_type("tools")[-1]
    assert event["state"] == "ready"
    assert event["text"] == "yt-dlp, ffmpeg y deno listos."
    update = [
        event for event in app.of_type("dialog_update") if event["id"] == welcome["id"]
    ][-1]
    assert update["data"]["tools"]["state"] == "ready"


def test_tools_finished_flags_an_update_failure_even_if_the_tool_is_present(make):
    app = make(first_run_done=False)

    app.controller.tools_finished(True, (("ffmpeg", "sin red"),))

    event = app.of_type("tools")[-1]
    assert event["state"] == "error"
    assert "✗ ffmpeg: sin red" in event["text"]


def test_tools_finished_lists_all_the_failures(make):
    app = make(first_run_done=False)

    app.controller.tools_finished(
        False, (("ffmpeg", "sin red"), ("deno", "404 no encontrado"))
    )

    event = app.of_type("tools")[-1]
    assert event["state"] == "error"
    assert "✗ ffmpeg: sin red" in event["text"]
    assert "✗ deno: 404 no encontrado" in event["text"]


def test_a_later_success_does_not_erase_a_previous_tool_error(make):
    app = make(first_run_done=False)

    app.controller.log_tools(
        "No se pudo instalar ffmpeg: sin red. Se reintentará en el próximo arranque.",
        controller_module.LEVEL_ERROR,
    )
    app.controller.log_tools("deno 2.0 instalado.", controller_module.LEVEL_OK)

    event = app.of_type("tools")[-1]
    assert event["state"] == "error"
    assert "✗ ffmpeg: sin red" in event["text"]


def test_escape_in_the_welcome_closes_it_without_saving(make):
    app = make(first_run_done=False)
    welcome = app.wait_dialog("welcome")

    assert app.controller.answer(welcome["id"], None) == {"ok": True}

    assert app.config.first_run_done is False
    assert [d for d in app.controller.ready()["dialogs"] if d["kind"] == "welcome"] == []


def test_welcome_does_not_pause_the_taskbar_during_a_job(make):
    app = make()
    started_call(app)
    before = list(app.taskbar.calls)

    app.controller.show_welcome()
    app.wait_dialog("welcome")

    assert ("paused",) not in app.taskbar.calls[len(before):]


# --- Ficha final, historial, aviso y errores (versión pública 2) ------------------


def _file(tmp_path, name="uno.mp4", data=b"abc"):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_video_summary_carries_the_files_card(app, tmp_path, monkeypatch):
    monkeypatch.setattr(
        controller_module.converter,
        "probe_media",
        lambda path, **kwargs: converter.MediaInfo(1920, 1080, 42.5, "h264", "aac"),
    )
    call = started_call(app, YOUTUBE_URL)
    first = _file(tmp_path, "uno.mp4", b"abc")
    second = _file(tmp_path, "dos.mp4", b"de")

    call.finish(result=[first, second])
    app.wait_state("finished")

    summary = app.of_type("summary")[-1]
    assert summary["kind"] == "video"
    assert summary["hint"] == ""
    assert summary["action"] == ""
    assert summary["detail"] == ""
    assert summary["files"] == [
        {
            "index": 0,
            "name": "uno.mp4",
            "size": 3,
            "width": 1920,
            "height": 1080,
            "duration": 42.5,
            "video_codec": "h264",
            "audio_codec": "aac",
        },
        {
            "index": 1,
            "name": "dos.mp4",
            "size": 2,
            "width": 1920,
            "height": 1080,
            "duration": 42.5,
            "video_codec": "h264",
            "audio_codec": "aac",
        },
    ]


def test_summary_probes_outside_the_lock_and_survives_a_failure(
    app, tmp_path, monkeypatch
):
    held = []

    def probe(path, **kwargs):
        held.append(app.controller._lock._is_owned())
        if path.name == "dos.mp4":
            raise converter.ConversionError("ffprobe roto")
        return converter.MediaInfo(1280, 720, 10.0, "vp9", "opus")

    monkeypatch.setattr(controller_module.converter, "probe_media", probe)
    call = started_call(app, YOUTUBE_URL)
    first = _file(tmp_path, "uno.mp4")
    second = _file(tmp_path, "dos.mp4")

    call.finish(result=[first, second])
    app.wait_state("finished")

    files = app.of_type("summary")[-1]["files"]
    assert held == [False, False]
    assert files[0]["width"] == 1280
    assert files[1]["width"] == 0
    assert files[1]["duration"] == 0.0
    assert files[1]["video_codec"] == ""
    assert any("No se pudo inspeccionar «dos.mp4»" in t for t in app.log_texts())


def test_music_summary_has_no_files_card(app, tmp_path):
    app.controller.submit(SPOTIFY_URL)
    call = app.wait_call(1)
    call.finish(result=[app.jobs.default_file()])
    app.wait_state("finished")

    summary = app.of_type("summary")[-1]
    assert summary["files"] == []
    assert summary["hint"] == ""
    assert summary["action"] == ""
    assert summary["detail"] == ""


def test_open_result_file_opens_the_file_of_the_last_summary(
    app, tmp_path, monkeypatch
):
    opened = []
    monkeypatch.setattr(controller_module.os, "startfile", lambda path: opened.append(path))
    call = started_call(app, YOUTUBE_URL)
    first = _file(tmp_path, "uno.mp4")
    call.finish(result=[first])
    app.wait_state("finished")

    assert app.controller.open_result_file(0) == {"ok": True}
    assert opened == [str(first)]
    assert "error" in app.controller.open_result_file(9)
    assert any("Esa pista no está en la tabla." in t for t in app.log_texts())


def test_open_result_file_says_when_the_file_is_gone(app, tmp_path, monkeypatch):
    monkeypatch.setattr(controller_module.os, "startfile", lambda path: None)
    call = started_call(app, YOUTUBE_URL)
    first = _file(tmp_path, "uno.mp4")
    call.finish(result=[first])
    app.wait_state("finished")
    first.unlink()

    result = app.controller.open_result_file(0)

    assert "error" in result
    assert str(first) in result["error"]
    assert any("El fichero ya no está" in t for t in app.log_texts())


def test_finished_job_is_added_to_history_and_marks_the_link(app, tmp_path):
    call = started_call(app, YOUTUBE_URL)
    one = _file(tmp_path, "uno.mp4")
    call.finish(result=[one])
    app.wait_state("finished")

    history = app.controller.history()
    assert history["ok"] is True
    entry = history["entries"][0]
    assert entry["url"] == YOUTUBE_URL
    assert entry["kind"] == "video"
    assert entry["count"] == 1
    assert entry["exists"] is True
    assert (tmp_path / "historial.jsonl").exists()

    app.controller.inspect(YOUTUBE_URL)
    wait_until(lambda: app.of_type("link"), "no emitió link")
    assert app.of_type("link")[-1]["seen"] == {
        "index": 0,
        "date": entry["date"],
        "title": entry["title"],
    }


def test_history_kind_is_audio_from_the_audio_tab(app, tmp_path):
    app.controller.set_option("tab", "audio")
    call = started_call(app, YOUTUBE_URL)
    call.finish(result=[_file(tmp_path, "uno.m4a")])
    app.wait_state("finished")

    assert app.controller.history()["entries"][0]["kind"] == "audio"


def test_history_loads_and_skips_bad_lines(make, tmp_path):
    path = tmp_path / "historial.jsonl"
    path.write_text(
        '{"date": "2026-12-04T10:00", "url": "https://x.com/a", "key": "x.com/a",'
        ' "title": "A", "kind": "video", "paths": ["a"], "folder": "F"}\n'
        "no es json\n",
        encoding="utf-8",
    )

    app = make()

    assert len(app.controller.history()["entries"]) == 1
    assert any(
        "El historial tenía 1 líneas ilegibles" in text for text in app.log_texts()
    )


def test_history_read_error_is_a_warning(make, tmp_path, monkeypatch):
    def broken(path):
        raise OSError("disco")

    monkeypatch.setattr(controller_module.history, "load", broken)

    app = make()

    assert app.controller.history() == {"ok": True, "entries": []}
    assert any("No se pudo leer el historial" in t for t in app.log_texts())


def test_open_history_opens_the_only_file(app, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(controller_module.os, "startfile", lambda path: opened.append(path))
    call = started_call(app, YOUTUBE_URL)
    one = _file(tmp_path, "uno.mp4")
    call.finish(result=[one])
    app.wait_state("finished")

    assert app.controller.open_history(0) == {"ok": True}
    assert opened == [str(one)]


def test_open_history_opens_the_folder_when_there_are_several(
    app, tmp_path, monkeypatch
):
    opened = []
    monkeypatch.setattr(controller_module.os, "startfile", lambda path: opened.append(path))
    call = started_call(app, YOUTUBE_URL)
    one = _file(tmp_path, "uno.mp4")
    two = _file(tmp_path, "dos.mp4")
    call.finish(result=[one, two])
    app.wait_state("finished")

    assert app.controller.open_history(0) == {"ok": True}
    assert opened == [str(tmp_path)]


def test_open_history_says_when_nothing_is_left(app, tmp_path, monkeypatch):
    monkeypatch.setattr(controller_module.os, "startfile", lambda path: None)
    call = started_call(app, YOUTUBE_URL)
    one = _file(tmp_path, "uno.mp4")
    call.finish(result=[one])
    app.wait_state("finished")
    one.unlink()

    result = app.controller.open_history(0)

    assert result == {"error": f"Ya no está en «{tmp_path}»."}
    assert any("Ya no está en" in t for t in app.log_texts())


def test_finished_job_notifies_when_the_window_is_not_active(app):
    call = started_call(app, YOUTUBE_URL)
    call.finish()
    app.wait_state("finished")

    assert app.dialogs.notifications == [
        ("joseante", f"«{YOUTUBE_URL}» listo")
    ]


def test_active_window_and_the_option_suppress_the_notification(make):
    app = make()
    app.dialogs.foreground = True
    started_call(app, YOUTUBE_URL).finish()
    app.wait_state("finished")
    assert app.dialogs.notifications == []

    other = make(notify_when_done=False)
    started_call(other, YOUTUBE_URL).finish()
    other.wait_state("finished")
    assert other.dialogs.notifications == []


def test_failure_notification_uses_the_advice(app):
    call = started_call(app, YOUTUBE_URL)
    call.finish(error=pipeline.JobError("Video unavailable"))
    app.wait_state("failed")

    assert app.dialogs.notifications == [
        ("joseante", f"No se pudo bajar «{YOUTUBE_URL}»: ya no existe")
    ]


def test_notify_failure_is_a_warning(app):
    def boom(title, text):
        raise OSError("sin shell")

    app.dialogs.notify = boom
    started_call(app, YOUTUBE_URL).finish()
    app.wait_state("finished")

    assert any("No se pudo mostrar el aviso" in t for t in app.log_texts())


def test_failed_job_always_emits_a_summary_with_advice(app):
    call = started_call(app, YOUTUBE_URL)
    call.finish(error=pipeline.JobError("ERROR: Video unavailable\nlínea basura"))
    app.wait_state("failed")

    summary = app.of_type("summary")[-1]
    assert summary["done"] == 0
    assert summary["text"] == "ya no existe"
    assert summary["hint"]
    assert summary["action"] == ""
    assert summary["detail"] == "línea basura"
    assert summary["login"] == ""
    assert summary["files"] == []


def test_failed_detail_is_cut_to_300_characters(app):
    call = started_call(app, YOUTUBE_URL)
    call.finish(error=pipeline.JobError("x" * 500))
    app.wait_state("failed")

    assert len(app.of_type("summary")[-1]["detail"]) == 300


def test_retry_failed_relaunches_the_saved_job(app):
    call = started_call(app, YOUTUBE_URL)
    call.finish(error=pipeline.JobError("timed out"))
    app.wait_state("failed")
    before = len(app.jobs.calls)

    assert app.controller.retry_failed() == {"ok": True}
    app.wait_call(before + 1)

    assert app.jobs.calls[-1].request.url == YOUTUBE_URL


def test_retry_failed_without_a_failure_says_so(app):
    result = app.controller.retry_failed()

    assert "error" in result
    assert any("No hay ningún trabajo fallido" in t for t in app.log_texts())


def test_retry_failed_queues_while_another_job_runs(app):
    call = started_call(app, YOUTUBE_URL)
    call.finish(error=pipeline.JobError("timed out"))
    app.wait_state("failed")
    started_call(app, "https://www.youtube.com/watch?v=otro")

    assert app.controller.retry_failed() == {"ok": True}
    assert app.controller._pending[0][0] == YOUTUBE_URL


def test_update_tools_uses_no_interval_and_retries_the_failure(app, monkeypatch):
    seen = []

    def ensure(folder, log, *, interval_hours=None):
        seen.append(interval_hours)
        return controller_module.tools.ToolsResult(True, ())

    monkeypatch.setattr(controller_module.tools, "ensure_tools", ensure)
    call = started_call(app, YOUTUBE_URL)
    call.finish(error=pipeline.JobError("failed to extract"))
    app.wait_state("failed")
    before = len(app.jobs.calls)

    assert app.controller.update_tools() == {"ok": True}
    app.wait_call(before + 1)

    assert seen == [0]
    assert app.jobs.calls[-1].request.url == YOUTUBE_URL


def test_update_tools_twice_says_it_is_already_running(app, monkeypatch):
    release = threading.Event()

    def ensure(folder, log, *, interval_hours=None):
        release.wait(WAIT_SECONDS)
        return controller_module.tools.ToolsResult(True, ())

    monkeypatch.setattr(controller_module.tools, "ensure_tools", ensure)

    assert app.controller.update_tools() == {"ok": True}
    result = app.controller.update_tools()
    release.set()

    assert result == {"error": "Ya se está actualizando."}


def test_update_tools_failure_is_logged(app, monkeypatch):
    monkeypatch.setattr(
        controller_module.tools,
        "ensure_tools",
        lambda folder, log, **kwargs: controller_module.tools.ToolsResult(False, ()),
    )

    assert app.controller.update_tools() == {"ok": True}
    wait_until(
        lambda: any(
            "No se pudieron actualizar las herramientas" in t
            for t in app.log_texts()
        ),
        "no avisó del fallo de actualización",
    )


def test_seen_is_hidden_outside_the_history_view(app, monkeypatch):
    started_call(app, YOUTUBE_URL).finish()
    app.wait_state("finished")
    monkeypatch.setattr(controller_module, "HISTORY_VIEW_MAX", 0)

    before = len(app.of_type("link"))
    app.controller.inspect(YOUTUBE_URL)
    wait_until(
        lambda: len(app.of_type("link")) > before, "no emitió link"
    )

    assert app.of_type("link")[-1]["seen"] is None


def test_finishing_reemits_the_link_of_the_field_with_the_new_index(app):
    call = started_call(app, YOUTUBE_URL)
    call.finish()
    app.wait_state("finished")

    links = app.of_type("link")
    assert links[-1]["url"] == YOUTUBE_URL
    assert links[-1]["seen"]["index"] == 0


def test_login_only_retries_the_failure_that_asked_for_login(make):
    app = make()
    call = started_call(app, YOUTUBE_URL)
    call.finish(error=pipeline.JobError("Video unavailable"))
    app.wait_state("failed")
    before = len(app.jobs.calls)

    assert app.controller.login("youtube") == {"ok": True}
    app.dialogs.cookie_records = [
        CookieRecord(".youtube.com", "/", True, 0, "SID", "abc")
    ]
    app.dialogs.on_closed()
    wait_until(lambda: not app.controller._login_window_open, "no cerró el login")

    assert len(app.jobs.calls) == before
    assert app.controller._failed_pending is not None


def test_login_of_another_site_does_not_retry_the_failure(make):
    app = make()
    call = started_call(app, "https://x.com/u/status/1")
    call.finish(error=pipeline.JobError("Sign in to confirm you're not a bot"))
    app.wait_state("failed")
    before = len(app.jobs.calls)

    assert app.controller.login("youtube") == {"ok": True}
    app.dialogs.cookie_records = [
        CookieRecord(".youtube.com", "/", True, 0, "SID", "abc")
    ]
    app.dialogs.on_closed()
    wait_until(lambda: not app.controller._login_window_open, "no cerró el login")

    assert len(app.jobs.calls) == before
    assert app.controller._failed_pending is not None


def test_retry_failed_keeps_the_pending_when_start_fails(app):
    call = started_call(app, YOUTUBE_URL)
    call.finish(error=pipeline.JobError("timed out"))
    app.wait_state("failed")
    app.controller._closing = True

    result = app.controller.retry_failed()

    assert "error" in result
    assert app.controller._failed_pending is not None


