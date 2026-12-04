"""Pruebas del módulo finder: búsqueda por pista sin red ni fuentes reales."""

import threading
from dataclasses import replace

import pytest

from joseante import finder
from joseante.bandcamp import BandcampError
from joseante.finder import (
    SoulseekFinder,
    SourceSearch,
    Sources,
    candidate_from_url,
    default_sources,
)
from joseante.release import (
    KIND_ALBUM,
    KIND_PLAYLIST,
    KIND_TRACK,
    SERVICE_BANDCAMP,
    Release,
    ReleaseChoice,
    ReleaseTrack,
)
from joseante.soulseek import SearchResult
from joseante.ytmusic import YTMusicError
from joseante.trackmatch import (
    LEVEL_SURE,
    SOURCE_BANDCAMP,
    SOURCE_MANUAL,
    SOURCE_SOULSEEK,
    SOURCE_SOUNDCLOUD,
    SOURCE_YOUTUBE,
    SOURCE_YTMUSIC,
    AlbumHit,
    Candidate,
    Match,
)

CHOICE = ReleaseChoice("Artista", "Disco", "2000")


def make_candidate(
    title,
    *,
    artist="Artista",
    duration=180.0,
    source=SOURCE_YOUTUBE,
    url=None,
    stream_url="",
):
    """Candidate con valores por defecto válidos y URL única si no se da."""
    return Candidate(
        source=source,
        url=url if url is not None else f"https://fuente/{title}".lower(),
        title=title,
        artist=artist,
        duration=duration,
        stream_url=stream_url,
    )


def make_track(title, *, artist="", number=1, duration=180.0, stream_url=""):
    """ReleaseTrack con valores por defecto válidos."""
    return ReleaseTrack(title, artist, number, duration, stream_url)


def make_album(*, artist="Artista", title="Disco", tracks=None):
    """Release de álbum; 3 pistas por defecto, todas sin audio propio."""
    if tracks is None:
        tracks = (
            make_track("Uno", number=1, duration=180.0),
            make_track("Dos", number=2, duration=200.0),
            make_track("Tres", number=3, duration=220.0),
        )
    return Release(
        service="spotify",
        kind=KIND_ALBUM,
        url="https://open.spotify.com/album/x",
        title=title,
        artist=artist,
        year="2000",
        cover_url="",
        tracks=tuple(tracks),
    )


def make_song(*, artist="Artista", title="Uno", duration=180.0):
    """Release de canción suelta con una sola pista."""
    return Release(
        service="spotify",
        kind=KIND_TRACK,
        url="https://open.spotify.com/track/x",
        title="",
        artist=artist,
        year="2000",
        cover_url="",
        tracks=(make_track(title, artist=artist, number=1, duration=duration),),
    )


class FakeSources:
    """Sources con dobles que registran cada consulta.

    Cada respuesta puede ser una lista de candidatos, una excepción (se lanza)
    o una función que recibe el argumento y devuelve la lista.
    """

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
        """`Sources` que delegan en este registrador."""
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


def youtube_by_title(durations):
    """Doble de YouTube que responde un candidato seguro por título consultado."""

    def search(query):
        title = query.split()[1]
        if title not in durations:
            return []
        return [
            make_candidate(
                title, duration=durations[title], url=f"https://youtube/{title}"
            )
        ]

    return search


# 1. El álbum entero está en YouTube Music.
def test_candidate_from_youtube_url_is_manual():
    candidate = candidate_from_url("https://www.youtube.com/watch?v=abc")

    assert candidate.source == SOURCE_MANUAL
    assert candidate.url == "https://www.youtube.com/watch?v=abc"
    assert candidate.title == ""
    assert candidate.artist == ""
    assert candidate.duration == 0.0


def test_candidate_from_bandcamp_track_with_stream():
    url = "https://x.bandcamp.com/track/cancion"
    release = Release(
        service=SERVICE_BANDCAMP,
        kind=KIND_TRACK,
        url=url,
        title="Cancion",
        artist="Banda",
        year="2020",
        cover_url="",
        tracks=(
            make_track(
                "Cancion",
                artist="Banda",
                duration=180.0,
                stream_url="https://bc/mp3",
            ),
        ),
    )

    candidate = candidate_from_url(url, fetch_bandcamp=lambda _: release)

    assert candidate.source == SOURCE_BANDCAMP
    assert candidate.url == url
    assert candidate.title == "Cancion"
    assert candidate.artist == "Banda"
    assert candidate.duration == 180.0
    assert candidate.stream_url == "https://bc/mp3"


def test_candidate_from_bandcamp_album_raises():
    url = "https://x.bandcamp.com/album/disco"
    release = Release(
        service=SERVICE_BANDCAMP,
        kind=KIND_ALBUM,
        url=url,
        title="Disco",
        artist="Banda",
        year="2020",
        cover_url="",
        tracks=(make_track("Uno", artist="Banda", duration=180.0),),
    )

    with pytest.raises(ValueError) as excinfo:
        candidate_from_url(url, fetch_bandcamp=lambda _: release)

    assert (
        str(excinfo.value)
        == "Ese enlace de Bandcamp no es una canción con escucha abierta."
    )


def test_candidate_from_text_without_http_raises():
    with pytest.raises(ValueError) as excinfo:
        candidate_from_url("no es un enlace")

    assert str(excinfo.value) == "Pega un enlace que empiece por http:// o https://."


# Paso 1: dos álbumes y parada.
def test_candidate_from_bandcamp_error_becomes_value_error():
    def fetch(url):
        raise BandcampError("página rota")

    with pytest.raises(ValueError) as excinfo:
        candidate_from_url("https://x.bandcamp.com/track/y", fetch_bandcamp=fetch)

    assert str(excinfo.value) == "página rota"


# Interfaz de las fuentes por defecto.
def test_default_sources_exposes_all_search_callables():
    src = default_sources()

    assert isinstance(src, Sources)
    assert all(
        callable(getattr(src, name))
        for name in (
            "search_albums",
            "album_tracks",
            "search_songs",
            "search_youtube",
            "search_soundcloud",
            "search_bandcamp",
        )
    )


def test_module_status_constants():
    assert (finder.STATUS_SURE, finder.STATUS_DOUBT, finder.STATUS_MISSING) == (
        "sure",
        "doubt",
        "missing",
    )


# --- Ampliación: orden de fuentes y Soulseek (2026-11) ----------------------


def make_playlist(tracks=None):
    """Release de playlist cuyas pistas traen artista propio."""
    if tracks is None:
        tracks = (
            make_track("Uno", artist="Alguien", number=1, duration=180.0),
            make_track("Dos", artist="Otro", number=2, duration=200.0),
        )
    return Release(
        service="spotify",
        kind=KIND_PLAYLIST,
        url="https://open.spotify.com/playlist/x",
        title="Mi lista",
        artist="",
        year="",
        cover_url="",
        tracks=tuple(tracks),
    )


def slsk_match(title, *, level=LEVEL_SURE):
    """Match de Soulseek para una pista."""
    candidate = Candidate(
        source=SOURCE_SOULSEEK,
        url=f"slsk://u/{title}",
        title=title,
        artist="Artista",
        duration=180.0,
        user="u",
        remote_path=title,
        size=100,
        ext=".flac",
    )
    return Match(candidate, level, 10.0, 0.0)


def with_soulseek(src, *, album=None, track=None):
    """`Sources` del registrador con dobles de Soulseek que anotan sus llamadas."""

    def record(kind, respond):
        def call(*args):
            src.calls.append((kind, args))
            if isinstance(respond, BaseException):
                raise respond
            return respond(*args)

        return call

    return replace(
        src.build(),
        soulseek_album=record("soulseek_album", album) if album is not None else None,
        soulseek_track=record("soulseek_track", track) if track is not None else None,
    )


def test_default_order_is_the_previous_chain():
    assert finder.DEFAULT_ORDER == (
        SOURCE_YTMUSIC,
        SOURCE_YOUTUBE,
        SOURCE_SOUNDCLOUD,
        SOURCE_BANDCAMP,
    )


@pytest.mark.parametrize(
    ("source", "kinds"),
    [
        (SOURCE_YTMUSIC, {"search_albums", "search_songs"}),
        (SOURCE_YOUTUBE, {"search_youtube"}),
        (SOURCE_SOUNDCLOUD, {"search_soundcloud"}),
        (SOURCE_BANDCAMP, {"search_bandcamp"}),
    ],
)
@pytest.mark.parametrize(
    "code", ["credentials", "kicked", "no_bridge", "port", "bridge_died"]
)
@pytest.mark.parametrize("step", ["album", "track"])
class FakeClient:
    """`SoulseekClient` falso que registra sus búsquedas."""

    def __init__(self, sources=()):
        self.searches = []
        self._sources = tuple(sources)

    def search(self, query, seconds, *, expected=None, variants=False, cancel=None):
        self.searches.append(
            {
                "query": query,
                "seconds": seconds,
                "expected": expected,
                "variants": variants,
                "cancel": cancel,
            }
        )
        return SearchResult(1, (query,), self._sources)


def slsk_source(*files):
    """`puntuacion.Fuente` con los ficheros dados como (nombre, duración)."""
    return {
        "usuario": "u",
        "carpeta": "Artista\\Disco",
        "libre": True,
        "velocidad": 1000,
        "cola": 0,
        "ficheros": [
            {
                "nombre": name,
                "ruta": f"@@x\\{name}",
                "tamano": 100,
                "duracion": duration,
            }
            for name, duration in files
        ],
    }


def test_soulseek_finder_album_searches_the_whole_disc():
    client = FakeClient([slsk_source(("01 Uno.flac", 180), ("02 Dos.flac", 200))])
    cancel = threading.Event()
    tracks = [("Artista", "Uno", 180.0), ("Artista", "Dos", 200.4)]

    found = SoulseekFinder(client, "flac", cancel).album("Artista, Otro", "Disco - Remastered 2011", tracks)

    assert client.searches == [
        {
            "query": "Artista Disco",
            "seconds": finder.ALBUM_SEARCH_SECONDS,
            "expected": [
                {"disco": 1, "numero": 1, "titulo": "Uno", "duracion": 180000},
                {"disco": 1, "numero": 2, "titulo": "Dos", "duracion": 200400},
            ],
            "variants": True,
            "cancel": cancel,
        }
    ]
    assert [matches[0].candidate.ext for matches in found] == [".flac", ".flac"]


def test_soulseek_finder_track_searches_one_song():
    client = FakeClient([slsk_source(("Uno.mp3", 180))])

    found = SoulseekFinder(client, "cualquiera").track("Artista", "Uno", 180.0)

    assert client.searches[0]["query"] == "Artista Uno"
    assert client.searches[0]["seconds"] == finder.TRACK_SEARCH_SECONDS
    assert client.searches[0]["variants"] is False
    assert client.searches[0]["expected"] is None
    assert [match.candidate.ext for match in found] == [".mp3"]


def test_default_sources_uses_soulseek_finder_only_when_given():
    client = FakeClient()
    assert default_sources().soulseek_album is None
    assert default_sources().soulseek_track is None

    sources = default_sources(None, SoulseekFinder(client, "flac"))
    sources.soulseek_track("Artista", "Uno", 180.0)

    assert client.searches[0]["query"] == "Artista Uno"

# --- on_source y on_track ----------------------------------------------------


def _raiser(error):
    """Fuente de Soulseek que siempre falla con `error`."""

    def run(*args):
        raise error

    return run


# --- alternativas a la cola de Soulseek ---------------------------------------




# --- SourceSearch: una fuente, un conjunto de pistas -------------------------


def test_source_search_only_looks_at_the_requested_tracks():
    calls = []
    sources = FakeSources(
        search_youtube=lambda query: calls.append(query)
        or [make_candidate("Uno", url="https://youtube/uno")]
    )
    searcher = SourceSearch(make_album(), CHOICE, sources=sources.build())

    found = searcher.search(SOURCE_YOUTUBE, [1])

    assert set(found) == {1}
    assert len(calls) == 1


def test_source_search_skips_tracks_with_their_own_stream():
    calls = []
    tracks = (
        make_track("Uno", number=1, stream_url="https://bandcamp/uno"),
        make_track("Dos", number=2),
    )
    sources = FakeSources(search_youtube=lambda query: calls.append(query) or [])
    searcher = SourceSearch(make_album(tracks=tracks), CHOICE, sources=sources.build())

    found = searcher.search(SOURCE_YOUTUBE, [1, 2])

    assert set(found) == {2}
    assert all("Dos" in query for query in calls)  # la 1 no se busca


def test_source_search_keeps_concurrent_calls_isolated():
    """Dos búsquedas a la vez no comparten `matches` ni `source`."""
    barrier = threading.Barrier(2)

    def youtube(query):
        barrier.wait(5)
        return [make_candidate("Uno", source=SOURCE_YOUTUBE, url="https://y/1")]

    def soundcloud(query):
        barrier.wait(5)
        return [
            make_candidate(
                "Dos", source=SOURCE_SOUNDCLOUD, duration=200.0, url="https://s/2"
            )
        ]

    sources = FakeSources(
        search_youtube=youtube, search_soundcloud=soundcloud
    )
    searcher = SourceSearch(make_album(), CHOICE, sources=sources.build())
    results = {}

    def run(source, indexes):
        results[source] = searcher.search(source, indexes)

    threads = [
        threading.Thread(target=run, args=(SOURCE_YOUTUBE, [1])),
        threading.Thread(target=run, args=(SOURCE_SOUNDCLOUD, [2])),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()

    assert set(results[SOURCE_YOUTUBE]) == {1}
    assert results[SOURCE_YOUTUBE][1][0].candidate.source == SOURCE_YOUTUBE
    assert set(results[SOURCE_SOUNDCLOUD]) == {2}
    assert results[SOURCE_SOUNDCLOUD][2][0].candidate.source == SOURCE_SOUNDCLOUD


def test_source_search_cancelled_raises_job_error():
    cancel = threading.Event()
    cancel.set()
    searcher = SourceSearch(make_album(), CHOICE, cancel=cancel)

    with pytest.raises(Exception) as excinfo:
        searcher.search(SOURCE_YOUTUBE, [1])

    assert str(excinfo.value) == "cancelado"


def test_source_search_notifies_each_track_once_in_the_query_pass():
    sources = FakeSources(
        search_songs=[
            make_candidate(
                "Uno", source=SOURCE_YTMUSIC, url="https://ytm/uno"
            )
        ]
    )
    searcher = SourceSearch(make_song(), CHOICE, sources=sources.build())
    notified = []

    found = searcher.search(
        SOURCE_YTMUSIC,
        [1],
        lambda index, matches: notified.append((index, matches)),
    )

    assert [index for index, _ in notified] == [1]
    assert notified[0][1][0].candidate.url == "https://ytm/uno"
    assert set(found) == {1}


def test_source_search_notifies_each_track_once_after_the_album_pass():
    sources = FakeSources(
        search_albums=[AlbumHit("browse", "Disco", "Artista", "2000")],
        album_tracks=[
            make_candidate(
                "Uno", duration=180.0, source=SOURCE_YTMUSIC, url="https://ytm/1"
            ),
            make_candidate(
                "Dos", duration=200.0, source=SOURCE_YTMUSIC, url="https://ytm/2"
            ),
            make_candidate(
                "Tres", duration=220.0, source=SOURCE_YTMUSIC, url="https://ytm/3"
            ),
        ],
    )
    searcher = SourceSearch(make_album(), CHOICE, sources=sources.build())
    notified = []

    found = searcher.search(
        SOURCE_YTMUSIC,
        [1, 2, 3],
        lambda index, matches: notified.append((index, list(matches))),
    )

    assert [index for index, _ in notified] == [1, 2, 3]
    assert all(matches for _, matches in notified)
    assert set(found) == {1, 2, 3}


def test_soulseek_album_pass_notifies_every_sure_track():
    notified = []
    sources = with_soulseek(
        FakeSources(),
        album=lambda artist, album, tracks: [
            [slsk_match("Uno")],
            [slsk_match("Dos")],
            [slsk_match("Tres")],
        ],
    )
    search = finder._Search(
        fetched=make_album(),
        choice=CHOICE,
        infos={
            1: ("Artista", "Uno", 180.0),
            2: ("Artista", "Dos", 200.0),
            3: ("Artista", "Tres", 220.0),
        },
        matches={1: [], 2: [], 3: []},
        sources=sources,
        states=finder._source_states(),
        warn=lambda text: None,
        cancel=None,
        on_progress=None,
        on_track=lambda index, matches: notified.append(index),
    )

    finder._soulseek_album_pass(search)

    assert notified == [1, 2, 3]


def test_source_search_notifies_after_the_soulseek_album_pass():
    sources = with_soulseek(
        FakeSources(),
        album=lambda artist, album, tracks: [
            [slsk_match("Uno")],
            [slsk_match("Dos")],
            [slsk_match("Tres")],
        ],
    )
    searcher = SourceSearch(make_album(), CHOICE, sources=sources)
    notified = []

    found = searcher.search(
        SOURCE_SOULSEEK,
        [1, 2, 3],
        lambda index, matches: notified.append(index),
    )

    assert notified == [1, 2, 3]
    assert set(found) == {1, 2, 3}


def test_source_state_counts_concurrent_failures():
    state = finder._SourceState()
    warnings = []

    def fail():
        for _ in range(100):
            state.fail("YouTube", YTMusicError("sin respuesta"), warnings.append)

    threads = [threading.Thread(target=fail) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)

    assert state.failures == 1000
    assert len(warnings) == 1
    assert state.disabled is True
