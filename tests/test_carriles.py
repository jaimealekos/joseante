"""Pruebas de carriles: búsqueda y descarga en paralelo, con dobles y eventos."""

import threading

import pytest

from joseante import carriles
from joseante.jobevents import PHASE_FOUND, PHASE_REVIEW
from joseante.pipeline import JobError
from joseante.trackmatch import (
    LEVEL_DOUBT,
    LEVEL_SURE,
    SOURCE_BANDCAMP,
    SOURCE_SOULSEEK,
    SOURCE_SOUNDCLOUD,
    SOURCE_YOUTUBE,
    SOURCE_YTMUSIC,
    Candidate,
    Match,
)
from joseante.carriles import (
    QUEUE_PLACE_KEEP,
    SOULSEEK_PARALLEL_DOWNLOADS,
    SOULSEEK_PARALLEL_SEARCHES,
    TrackSpec,
    lane_should_search,
    lanes_for,
    wait_limit,
)

ORDER = (SOURCE_SOULSEEK, SOURCE_YOUTUBE)
DEADLINE = 5.0  # segundos reales: un fallo no cuelga la prueba


def spec(index, *, total=2, stream_url="", source_url="", source=""):
    """Pista de los carriles con datos mínimos."""
    return TrackSpec(
        index=index,
        total=total,
        title=f"T{index}",
        artist="Artista",
        duration=180.0,
        stream_url=stream_url,
        source_url=source_url,
        source=source,
    )


def match(source, name, *, user="par", remote_path="", stream_url=""):
    """Match seguro de una fuente."""
    candidate = Candidate(
        source=source,
        url=f"https://{source}/{name}",
        title=name,
        artist="Artista",
        duration=180.0,
        user=user,
        remote_path=remote_path or name,
        size=1000,
        ext=".flac" if source == SOURCE_SOULSEEK else "",
        stream_url=stream_url,
    )
    return Match(candidate, LEVEL_SURE, 10.0, 0.0)


def doubt(source, name, *, user="par", remote_path=""):
    """Match dudoso de una fuente."""
    candidate = match(source, name, user=user, remote_path=remote_path).candidate
    return Match(candidate, LEVEL_DOUBT, 10.0, 0.0)


def deliver(on_track, found):
    """Avisa a carriles de cada pista, como hace finder."""
    for index, matches in found.items():
        on_track(index, matches)
    return found


def only(found, source):
    """Resultado de búsqueda de una fuente, con listas vacías para las demás."""

    def search(chosen, indexes, on_track):
        if chosen != source:
            return deliver(on_track, {index: [] for index in indexes})
        return deliver(on_track, {index: found.get(index, []) for index in indexes})

    return search


class Recorder:
    """Registra el orden de búsquedas y descargas."""

    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def add(self, text):
        with self.lock:
            self.events.append(text)

    def first(self, prefix):
        with self.lock:
            return next((text for text in self.events if text.startswith(prefix)), "")


def test_two_lanes_download_from_youtube_before_slow_soulseek_finishes():
    release = threading.Event()
    downloaded = threading.Event()
    recorder = Recorder()

    def search(source, indexes, on_track):
        if source == SOURCE_SOULSEEK:
            if 2 in indexes and not 1 in indexes:
                assert release.wait(DEADLINE), "la prueba no liberó Soulseek"
            return deliver(on_track, {index: [] for index in indexes})
        if source == SOURCE_YOUTUBE:
            return deliver(
                on_track,
                {index: [match(SOURCE_YOUTUBE, str(index))] for index in indexes},
            )
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        recorder.add(f"download {candidate.source} {index}")
        if candidate.source == SOURCE_YOUTUBE:
            downloaded.set()
        return f"{index}.mp3"

    result = {}

    def run():
        try:
            result["outcome"] = carriles.run(
                [spec(1), spec(2)],
                ORDER,
                search=search,
                download=download,
            )
        except BaseException as exc:  # la prueba comprueba el resultado
            result["error"] = exc

    worker = threading.Thread(target=run)
    worker.start()
    assert downloaded.wait(DEADLINE), "YouTube no bajó mientras Soulseek buscaba"
    assert recorder.first("download youtube") == "download youtube 1"
    release.set()
    worker.join(DEADLINE)

    assert "error" not in result
    assert set(result["outcome"].paths) == {1, 2}


def test_priority_waits_for_soulseek_before_youtube_downloads():
    soulseek_ready = threading.Event()
    youtube_tried = threading.Event()
    recorder = Recorder()

    def search(source, indexes, on_track):
        if source == SOURCE_SOULSEEK:
            soulseek_ready.wait(DEADLINE)
            return deliver(
                on_track,
                {index: [match(SOURCE_SOULSEEK, str(index))] for index in indexes},
            )
        if source == SOURCE_YOUTUBE:
            return deliver(
                on_track,
                {index: [match(SOURCE_YOUTUBE, str(index))] for index in indexes},
            )
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        if candidate.source == SOURCE_YOUTUBE:
            youtube_tried.set()
        recorder.add(f"{candidate.source} {index}")
        return f"{index}"

    result = {}

    def run():
        result["outcome"] = carriles.run(
            [spec(1)], ORDER, search=search, download=download
        )

    worker = threading.Thread(target=run)
    worker.start()
    assert not youtube_tried.wait(0.2), "YouTube empezó antes de que Soulseek contestara"
    soulseek_ready.set()
    worker.join(DEADLINE)

    assert result["outcome"].paths[1].endswith("1")
    assert recorder.events == ["soulseek 1"]


def test_a_queued_download_does_not_block_the_others_lanes():
    cancel = threading.Event()
    recorder = Recorder()

    def search(source, indexes, on_track):
        if source == SOURCE_SOULSEEK:
            return deliver(
                on_track,
                {
                    index: [match(SOURCE_SOULSEEK, str(index))]
                    for index in indexes
                },
            )
        if source == SOURCE_YOUTUBE:
            return deliver(
                on_track,
                {
                    index: [match(SOURCE_YOUTUBE, str(index))]
                    for index in indexes
                },
            )
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        if index == 2:
            while not cancel.wait(0.01):
                pass
            return "2"
        recorder.add(f"done {index}")
        return str(index)

    result = {}

    def run():
        try:
            carriles.run([spec(1), spec(2), spec(3)], ORDER, search=search, download=download, cancel=cancel)
        except JobError:
            result["cancelled"] = True

    worker = threading.Thread(target=run)
    worker.start()
    deadline = threading.Event()
    for _ in range(500):
        if "done 1" in recorder.events and "done 3" in recorder.events:
            break
        deadline.wait(0.01)
    assert "done 1" in recorder.events
    assert "done 3" in recorder.events
    cancel.set()
    worker.join(DEADLINE)
    assert result.get("cancelled") is True


def test_drm_is_not_retried_and_moves_to_the_next_source():
    recorder = Recorder()
    phases = []

    def search(source, indexes, on_track):
        if source == SOURCE_SOUNDCLOUD:
            return deliver(on_track, {1: [match(SOURCE_SOUNDCLOUD, "malo")]})
        if source == SOURCE_YOUTUBE:
            return deliver(on_track, {1: [match(SOURCE_YOUTUBE, "bueno")]})
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        recorder.add(candidate.source)
        if candidate.source == SOURCE_SOUNDCLOUD:
            raise carriles.DownloadFailed("ERROR: DRM protected")
        return "final.mp3"

    outcome = carriles.run(
        [spec(1)],
        (SOURCE_SOUNDCLOUD, SOURCE_YOUTUBE),
        search=search,
        download=download,
        on_phase=lambda index, phase, **fields: phases.append((phase, fields)),
    )

    assert recorder.events == ["soundcloud", "youtube"]
    assert outcome.paths[1].endswith("final.mp3")
    errors = [fields["error"] for phase, fields in phases if phase == PHASE_FOUND and "error" in fields]
    assert errors == ["DRM en SoundCloud → YouTube"]


def test_transient_error_retries_the_same_candidate_once():
    calls = []

    def search(source, indexes, on_track):
        if source == SOURCE_YOUTUBE:
            return deliver(on_track, {1: [match(SOURCE_YOUTUBE, "uno")]})
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        calls.append(candidate.url)
        if len(calls) == 1:
            raise carriles.DownloadFailed("HTTP Error 403: Forbidden")
        return "ok.mp3"

    outcome = carriles.run(
        [spec(1)], (SOURCE_YOUTUBE,), search=search, download=download
    )

    assert calls == ["https://youtube/uno", "https://youtube/uno"]
    assert 1 in outcome.paths


def test_unique_candidate_has_no_wait_limit_and_an_alternative_does():
    seen = []
    youtube_ready = threading.Event()

    def search(source, indexes, on_track):
        if source == SOURCE_SOULSEEK:
            return deliver(on_track, {1: [match(SOURCE_SOULSEEK, "uno")]})
        if source == SOURCE_YOUTUBE:
            youtube_ready.set()
            return deliver(on_track, {1: [match(SOURCE_YOUTUBE, "dos")]})
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        if candidate.source == SOURCE_SOULSEEK:
            youtube_ready.wait(DEADLINE)
            seen.append(limit())
            return "soulseek.flac"
        return "youtube.mp3"

    outcome = carriles.run(
        [spec(1)], ORDER, search=search, download=download, soulseek_wait=180
    )

    assert seen == [(180.0, True)]
    assert outcome.paths[1].endswith("soulseek.flac")


def test_lower_priority_source_searched_by_downloader_keeps_its_place():
    def search(source, indexes, on_track):
        if source == SOURCE_YOUTUBE:
            return deliver(
                on_track,
                {index: [match(SOURCE_YOUTUBE, str(index))] for index in indexes},
            )
        return deliver(on_track, {index: [] for index in indexes})

    calls = []

    def download(index, candidate, attempt, attempts, limit, alternatives):
        calls.append((candidate.source, limit()))
        return "ok.mp3"

    outcome = carriles.run(
        [spec(1)], (SOURCE_YOUTUBE,), search=search, download=download
    )
    assert calls == [(SOURCE_YOUTUBE, (180.0, False))]
    assert 1 in outcome.paths


def test_slow_youtube_keeps_the_soulseek_wait_limit():
    release = threading.Event()
    seen = []

    def search(source, indexes, on_track):
        if source == SOURCE_YOUTUBE:
            release.wait(DEADLINE)
            return deliver(on_track, {index: [] for index in indexes})
        return deliver(
            on_track,
            {index: [match(SOURCE_SOULSEEK, str(index))] for index in indexes},
        )

    def download(index, candidate, attempt, attempts, limit, alternatives):
        seen.append(limit())
        release.set()
        return "soulseek.flac"

    outcome = carriles.run(
        [spec(1)],
        (SOURCE_SOULSEEK, SOURCE_YOUTUBE),
        search=search,
        download=download,
        soulseek_wait=180,
    )

    assert seen == [(180.0, True)]
    assert 1 in outcome.paths


@pytest.mark.parametrize(
    ("base", "place", "received", "alternative", "expected"),
    [
        # Llegan bytes: base desde el último byte, haya o no alternativa.
        (180.0, -1, 10, True, 180.0),
        (180.0, -1, 10, False, 180.0),
        (180.0, 4, 10, False, 180.0),
        # Puesto conocido y bajo: sin límite.
        (180.0, 3, 0, True, 0.0),
        (180.0, 0, 0, False, 0.0),
        # Puesto alto: base con alternativa, sin límite sin ella (se conserva).
        (180.0, 4, 0, True, 180.0),
        (180.0, 4, 0, False, 0.0),
        # Sin puesto y sin bytes: base siempre, aunque no haya alternativa.
        (180.0, -1, 0, True, 180.0),
        (180.0, -1, 0, False, 180.0),
    ],
)
def test_wait_limit_rules(base, place, received, alternative, expected):
    assert wait_limit(base, place, received, alternative) == expected


def test_soulseek_lane_leaves_a_track_already_downloading_higher():
    matches = [match(SOURCE_YOUTUBE, "uno")]

    assert not lane_should_search(
        source=SOURCE_SOULSEEK,
        lane_sources=(SOURCE_SOULSEEK,),
        order=ORDER,
        matches=matches,
        searched={SOURCE_YOUTUBE},
        downloading=True,
        finished=False,
        stream_url="",
    )
    assert lane_should_search(
        source=SOURCE_YOUTUBE,
        lane_sources=(SOURCE_YTMUSIC, SOURCE_YOUTUBE),
        order=ORDER,
        matches=[],
        searched=set(),
        downloading=False,
        finished=False,
        stream_url="",
    )


def test_lanes_and_constants_match_the_contract():
    names = {(lane.name, lane.sources, lane.searches, lane.downloads) for lane in lanes_for(ORDER)}
    assert (carriles.LANE_SOULSEEK, (SOURCE_SOULSEEK,), SOULSEEK_PARALLEL_SEARCHES, SOULSEEK_PARALLEL_DOWNLOADS) in names
    assert (carriles.LANE_YOUTUBE, (SOURCE_YOUTUBE,), 1, 2) in names
    assert QUEUE_PLACE_KEEP == 3


def test_stream_track_goes_to_bandcamp_without_searching():
    searched = []

    def search(source, indexes, on_track):
        searched.append(source)
        return deliver(on_track, {index: [] for index in indexes})

    calls = []

    def download(index, candidate, attempt, attempts, limit, alternatives):
        calls.append((candidate.source, candidate.stream_url))
        return "stream.mp3"

    outcome = carriles.run(
        [spec(1, stream_url="https://bandcamp/uno")],
        (SOURCE_YOUTUBE,),
        search=search,
        download=download,
    )

    assert searched == []
    assert calls == [(SOURCE_BANDCAMP, "https://bandcamp/uno")]
    assert 1 in outcome.paths


def test_cancel_stops_searches_and_downloads_without_live_threads():
    cancel = threading.Event()
    started = threading.Event()
    before = set(threading.enumerate())
    errors = []

    def search(source, indexes, on_track):
        started.set()
        while not cancel.wait(0.01):
            pass
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        while not cancel.wait(0.01):
            pass
        raise JobError("cancelado")

    def run():
        try:
            carriles.run(
                [spec(1)],
                ORDER,
                search=search,
                download=download,
                cancel=cancel,
            )
        except JobError as exc:
            errors.append(str(exc))

    worker = threading.Thread(target=run)
    worker.start()
    assert started.wait(DEADLINE)
    cancel.set()
    worker.join(DEADLINE)

    assert errors == ["cancelado"]
    new_threads = [
        thread
        for thread in threading.enumerate()
        if thread not in before and thread.is_alive()
    ]
    assert new_threads == []


def test_a_match_that_arrives_after_done_does_not_change_the_row():
    soulseek = threading.Event()
    phases = []

    def search(source, indexes, on_track):
        if source == SOURCE_YOUTUBE:
            return deliver(
                on_track,
                {index: [match(SOURCE_YOUTUBE, str(index))] for index in indexes},
            )
        if source == SOURCE_SOULSEEK:
            soulseek.wait(DEADLINE)
            return deliver(
                on_track,
                {index: [match(SOURCE_SOULSEEK, str(index))] for index in indexes},
            )
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        if candidate.source == SOURCE_YOUTUBE:
            soulseek.set()
        return f"{index}.mp3"

    outcome = carriles.run(
        [spec(1)],
        (SOURCE_YOUTUBE, SOURCE_SOULSEEK),
        search=search,
        download=download,
        on_phase=lambda index, phase, **fields: phases.append((phase, fields)),
    )

    assert outcome.paths[1].endswith(".mp3")
    assert not any(
        phase == PHASE_FOUND and fields.get("source") == SOURCE_SOULSEEK
        for phase, fields in phases
    )


def test_search_progress_finishes_at_one_even_when_the_track_finishes():
    steps = []

    def search(source, indexes, on_track):
        if source == SOURCE_YOUTUBE:
            return deliver(
                on_track,
                {index: [match(SOURCE_YOUTUBE, str(index))] for index in indexes},
            )
        return deliver(on_track, {index: [] for index in indexes})

    carriles.run(
        [spec(1)],
        ORDER,
        search=search,
        download=lambda *args: "uno.mp3",
        on_step=steps.append,
    )

    assert steps[0] == 0.0
    assert steps[-1] == 1.0


def test_http_codes_need_a_word_boundary():
    assert carriles.short_error("error 1404 interno") != "404"
    assert carriles.short_error("HTTP Error 404: Not Found") == "404"


def test_lane_threads_are_daemon():
    release = threading.Event()
    started = threading.Event()
    before = set(threading.enumerate())

    def download(index, candidate, attempt, attempts, limit, alternatives):
        started.set()
        release.wait(DEADLINE)
        return "uno.mp3"

    worker = threading.Thread(
        target=lambda: carriles.run(
            [spec(1)],
            (SOURCE_YOUTUBE,),
            search=only({1: [match(SOURCE_YOUTUBE, "uno")]}, SOURCE_YOUTUBE),
            download=download,
        )
    )
    worker.start()
    assert started.wait(DEADLINE)
    new = [
        thread
        for thread in threading.enumerate()
        if thread not in before and thread.name in ("_search_lane", "_download_lane")
    ]
    assert new and all(thread.daemon for thread in new)
    release.set()
    worker.join(DEADLINE)


def test_wait_limit_reads_the_board_under_its_lock(monkeypatch):
    seen = []
    original = carriles._Board.has_alternative

    def guarded(self, index, candidate):
        seen.append(self.lock._is_owned())
        return original(self, index, candidate)

    monkeypatch.setattr(carriles._Board, "has_alternative", guarded)

    def search(source, indexes, on_track):
        if source == SOURCE_YOUTUBE:
            return deliver(
                on_track,
                {index: [match(SOURCE_YOUTUBE, str(index))] for index in indexes},
            )
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        limit()
        return "uno.mp3"

    carriles.run([spec(1)], (SOURCE_YOUTUBE,), search=search, download=download)

    assert seen and all(seen)


def test_cancel_during_a_multi_track_soulseek_search_raises_job_error():
    cancel = threading.Event()
    started = threading.Event()
    release = threading.Event()
    specs = [spec(index, total=5) for index in range(1, 6)]

    def search(source, indexes, on_track):
        if source == SOURCE_SOULSEEK:
            started.set()
            release.wait(DEADLINE)
        return deliver(on_track, {index: [] for index in indexes})

    result = {}

    def run():
        try:
            carriles.run(
                specs,
                (SOURCE_SOULSEEK,),
                search=search,
                download=lambda *args: "uno.mp3",
                cancel=cancel,
            )
        except JobError as exc:
            result["error"] = str(exc)

    worker = threading.Thread(target=run)
    worker.start()
    assert started.wait(DEADLINE)
    cancel.set()
    release.set()
    worker.join(DEADLINE)

    assert result.get("error") == "cancelado"


def test_classify_http_codes_uses_the_same_word_boundary():
    assert carriles.classify_error("error 1404 interno") == carriles.CLASS_OTHER
    assert carriles.classify_error("HTTP Error 404: Not Found") == carriles.CLASS_DEFINITIVE
    assert carriles.classify_error("HTTP Error 403: Forbidden") == carriles.CLASS_TRANSIENT


FULL_ORDER = (
    SOURCE_SOULSEEK,
    SOURCE_YOUTUBE,
    SOURCE_SOUNDCLOUD,
    SOURCE_BANDCAMP,
    SOURCE_YTMUSIC,
)


def lane_sources(order, name):
    """Fuentes de un carril concreto."""
    return next(lane.sources for lane in lanes_for(order) if lane.name == name)


def test_lanes_for_keeps_the_user_order_inside_the_youtube_lane():
    assert lane_sources(
        (SOURCE_YOUTUBE, SOURCE_YTMUSIC, SOURCE_SOULSEEK), carriles.LANE_YOUTUBE
    ) == (SOURCE_YOUTUBE, SOURCE_YTMUSIC)
    assert lane_sources(
        (SOURCE_YTMUSIC, SOURCE_YOUTUBE, SOURCE_SOULSEEK), carriles.LANE_YOUTUBE
    ) == (SOURCE_YTMUSIC, SOURCE_YOUTUBE)


def test_youtube_lane_follows_the_user_order_and_does_not_deadlock():
    searched = {}
    downloaded = []

    def search(source, indexes, on_track):
        searched.setdefault(source, []).append(tuple(indexes))
        found = {}
        for index in indexes:
            if source == SOURCE_YTMUSIC:
                found[index] = [match(SOURCE_YTMUSIC, str(index))]
            elif source == SOURCE_BANDCAMP and index == 2:
                found[index] = [match(SOURCE_BANDCAMP, str(index))]
            else:
                found[index] = []
        return deliver(on_track, found)

    def download(index, candidate, attempt, attempts, limit, alternatives):
        downloaded.append((index, candidate.source))
        return f"{index}.mp3"

    result = {}

    def run():
        result["outcome"] = carriles.run(
            [spec(1, total=2), spec(2, total=2)],
            FULL_ORDER,
            search=search,
            download=download,
        )

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(DEADLINE)

    assert not worker.is_alive(), "los carriles no terminaron: interbloqueo"
    assert sorted(result["outcome"].paths) == [1, 2]
    # YouTube es de prioridad mayor que YT Music y tiene que buscarla antes.
    assert searched[SOURCE_YOUTUBE] == [(1, 2)]
    assert (1, SOURCE_YTMUSIC) in downloaded
    assert (2, SOURCE_BANDCAMP) in downloaded


def test_a_track_starts_downloading_before_a_slow_batch_finishes():
    downloaded = threading.Event()
    early = []

    def search(source, indexes, on_track):
        found = {index: [match(SOURCE_YOUTUBE, str(index))] for index in indexes}
        on_track(1, found[1])
        # La 1 tiene que bajar mientras el resto del lote sigue buscándose.
        early.append(downloaded.wait(DEADLINE))
        for index in indexes:
            if index != 1:
                on_track(index, found[index])
        return found

    def download(index, candidate, attempt, attempts, limit, alternatives):
        if index == 1:
            downloaded.set()
        return f"{index}.mp3"

    outcome = carriles.run(
        [spec(1, total=2), spec(2, total=2)],
        (SOURCE_YOUTUBE,),
        search=search,
        download=download,
    )

    assert early == [True]
    assert sorted(outcome.paths) == [1, 2]


def test_a_second_error_is_chained_to_the_first():
    barrier = threading.Barrier(2)

    def search(source, indexes, on_track):
        if source == SOURCE_YOUTUBE:
            return deliver(
                on_track,
                {index: [match(SOURCE_YOUTUBE, str(index))] for index in indexes},
            )
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        barrier.wait(DEADLINE)
        raise RuntimeError(f"fallo {index}")

    with pytest.raises(RuntimeError) as excinfo:
        carriles.run(
            [spec(1), spec(2)],
            (SOURCE_YOUTUBE,),
            search=search,
            download=download,
        )

    assert excinfo.value.__cause__ is not None


def test_source_settled_counts_a_lane_that_will_not_search():
    board = carriles._Board(
        [spec(1)],
        (SOURCE_YOUTUBE, SOURCE_YTMUSIC),
        cancel=None,
        on_phase=None,
        on_source=None,
        on_step=None,
    )
    track = board.tracks[1]
    track.matches = [
        match(SOURCE_YOUTUBE, str(number))
        for number in range(carriles.MAX_SURE_ATTEMPTS + 1)
    ]

    # YT Music no buscará porque YouTube ya tiene seguras sin probar.
    assert board.source_settled(track, SOURCE_YTMUSIC) is True
    assert board.source_settled(track, SOURCE_YOUTUBE) is False


def test_youtube_sures_beyond_the_cap_let_ytmusic_search():
    calls = []
    downloaded = []

    def search(source, indexes, on_track):
        calls.append(source)
        if source == SOURCE_YOUTUBE:
            return deliver(
                on_track,
                {
                    index: [
                        match(SOURCE_YOUTUBE, str(number))
                        for number in range(carriles.MAX_SURE_ATTEMPTS + 1)
                    ]
                    for index in indexes
                },
            )
        if source == SOURCE_YTMUSIC:
            return deliver(
                on_track,
                {index: [match(SOURCE_YTMUSIC, str(index))] for index in indexes},
            )
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        downloaded.append(candidate.source)
        if candidate.source == SOURCE_YOUTUBE:
            raise carriles.DownloadFailed("sin datos")
        return f"{index}.mp3"

    outcome = carriles.run(
        [spec(1)],
        (SOURCE_YOUTUBE, SOURCE_YTMUSIC),
        search=search,
        download=download,
    )

    assert outcome.paths[1].endswith(".mp3")
    assert downloaded.count(SOURCE_YOUTUBE) == carriles.MAX_SURE_ATTEMPTS
    assert SOURCE_YTMUSIC in downloaded
    assert SOURCE_YTMUSIC in calls


def test_a_search_that_does_not_notify_marks_the_track_searched():
    cancel = threading.Event()
    calls = []
    result = {}

    def search(source, indexes, on_track):
        calls.append(tuple(indexes))
        return {index: [] for index in indexes}

    def run():
        try:
            result["outcome"] = carriles.run(
                [spec(1)],
                (SOURCE_YOUTUBE,),
                search=search,
                download=lambda *args: "no.mp3",
                cancel=cancel,
            )
        except JobError as exc:
            result["error"] = str(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(DEADLINE)
    if worker.is_alive():
        cancel.set()
        worker.join(DEADLINE)

    assert not worker.is_alive()
    assert "outcome" in result
    assert calls == [(1,)]


def test_the_bandcamp_lane_added_for_stream_tracks_does_not_search_others():
    def search(source, indexes, on_track):
        if source == SOURCE_BANDCAMP:
            return deliver(
                on_track,
                {index: [match(SOURCE_BANDCAMP, str(index))] for index in indexes},
            )
        return deliver(on_track, {index: [] for index in indexes})

    outcome = carriles.run(
        [spec(1, stream_url="https://bandcamp/uno"), spec(2)],
        (SOURCE_YOUTUBE,),
        search=search,
        download=lambda *args: "ok.mp3",
    )

    assert 1 in outcome.paths
    assert 2 not in outcome.paths


def test_soulseek_parallel_search_reports_found_once_per_track():
    phases = []

    def search(source, indexes, on_track):
        return deliver(
            on_track,
            {index: [match(SOURCE_SOULSEEK, str(index))] for index in indexes},
        )

    carriles.run(
        [spec(1), spec(2)],
        (SOURCE_SOULSEEK,),
        search=search,
        download=lambda *args: "ok.mp3",
        on_phase=lambda index, phase, **fields: phases.append(
            (index, phase, fields.get("source"))
        ),
    )

    found = [
        (index, source)
        for index, phase, source in phases
        if phase == PHASE_FOUND
    ]
    assert sorted(found) == [
        (1, SOURCE_SOULSEEK),
        (2, SOURCE_SOULSEEK),
    ]


@pytest.mark.parametrize(
    ("reason", "found"),
    [("missing", []), ("doubt", [doubt(SOURCE_YOUTUBE, "dudosa")])],
)
def test_finalize_reviews_a_track_before_the_other_download_ends(reason, found):
    started = threading.Event()
    release = threading.Event()
    reviews = []
    result = {}

    def search(source, indexes, on_track):
        # La 2 empieza a bajar y se queda colgada antes de buscar la 1.
        on_track(2, [match(SOURCE_YOUTUBE, "dos")])
        assert started.wait(DEADLINE), "la descarga de la 2 no arrancó"
        on_track(1, found)
        return {1: found, 2: [match(SOURCE_YOUTUBE, "dos")]}

    def download(index, candidate, attempt, attempts, limit, alternatives):
        if index == 2:
            started.set()
            assert release.wait(DEADLINE), "la revisión de la 1 no llegó"
        return f"{index}.mp3"

    def on_phase(index, phase, **fields):
        if index == 1 and phase == PHASE_REVIEW:
            reviews.append((fields.get("reason"), release.is_set()))
            release.set()

    def run():
        result["outcome"] = carriles.run(
            [spec(1), spec(2)],
            (SOURCE_YOUTUBE,),
            search=search,
            download=download,
            on_phase=on_phase,
        )

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(DEADLINE)
    if worker.is_alive():
        release.set()
        worker.join(DEADLINE)

    assert not worker.is_alive()
    assert reviews == [(reason, False)]
    assert sorted(result["outcome"].paths) == [2]


# --- pistas con enlace propio (SoundCloud / YouTube Music) -----------------


def test_source_url_track_downloads_in_its_lane_without_searching():
    searched = []
    calls = []

    def search(source, indexes, on_track):
        searched.append(source)
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        calls.append((index, candidate.source, candidate.url))
        return "directa.mp3"

    outcome = carriles.run(
        [
            spec(
                1,
                source_url="https://soundcloud.com/a/b",
                source=SOURCE_SOUNDCLOUD,
            )
        ],
        (SOURCE_YOUTUBE, SOURCE_SOUNDCLOUD),
        search=search,
        download=download,
    )

    assert searched == []
    assert calls == [(1, SOURCE_SOUNDCLOUD, "https://soundcloud.com/a/b")]
    assert outcome.paths[1].endswith("directa.mp3")


def test_source_url_track_gets_its_lane_even_if_source_is_not_active():
    searched = []
    calls = []

    def search(source, indexes, on_track):
        searched.append(source)
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        calls.append(candidate.source)
        return "directa.mp3"

    outcome = carriles.run(
        [
            spec(
                1,
                source_url="https://music.youtube.com/watch?v=uno",
                source=SOURCE_YTMUSIC,
            )
        ],
        (),
        search=search,
        download=download,
    )

    assert searched == []
    assert calls == [SOURCE_YTMUSIC]
    assert 1 in outcome.paths


def test_source_url_track_failure_goes_to_review_as_failed():
    phases = []

    def search(source, indexes, on_track):
        return deliver(on_track, {index: [] for index in indexes})

    def download(index, candidate, attempt, attempts, limit, alternatives):
        raise carriles.DownloadFailed("no se pudo bajar")

    outcome = carriles.run(
        [
            spec(
                1,
                source_url="https://soundcloud.com/a/b",
                source=SOURCE_SOUNDCLOUD,
            )
        ],
        (SOURCE_SOUNDCLOUD,),
        search=search,
        download=download,
        on_phase=lambda index, phase, **fields: phases.append(
            (index, phase, fields.get("reason"))
        ),
    )

    assert outcome.failures == {1: "no se pudo bajar"}
    assert (1, PHASE_REVIEW, "failed") in phases
