"""Pruebas de la conversión de fuentes de Soulseek en candidatos clasificados."""

import pytest

from joseante.slsk_match import (
    ALBUM_SOURCE_PENALTY,
    ALLOWED_EXTENSIONS,
    MAX_ALBUM_SOURCES,
    rank_album,
    rank_track,
    track_candidates,
)
from joseante.soulseek import QUALITY_ANY, QUALITY_FLAC_ONLY, QUALITY_FLAC_PREFERRED
from joseante.trackmatch import LEVEL_DOUBT, LEVEL_SURE, SOURCE_SOULSEEK, classify

FOLDER = "@@share\\Radiohead\\OK Computer"


def _file(name, *, folder=FOLDER, duration=200, bitrate=0, size=1234):
    data = {"nombre": name, "ruta": f"{folder}\\{name}", "tamano": size}
    if duration:
        data["duracion"] = duration
    if bitrate:
        data["bitrate"] = bitrate
    return data


def _source(files, *, user="ana", folder=FOLDER, free=True, speed=0, queue=0):
    return {
        "usuario": user,
        "carpeta": folder,
        "ficheros": files,
        "libre": free,
        "velocidad": speed,
        "cola": queue,
    }


def _one(source):
    return track_candidates([source])[0]


def test_extensiones_admitidas():
    assert ALLOWED_EXTENSIONS == (".flac", ".mp3")


def test_track_candidates_descarta_extensiones_no_admitidas():
    names = ["01 - A.m4a", "02 - B.ogg", "03 - C.wav", "04 - D.flac", "05 - E.mp3", "cover.jpg"]
    candidates = track_candidates([_source([_file(name) for name in names])])
    assert [candidate.title for candidate in candidates] == ["D", "E"]


def test_track_candidates_conserva_flac_en_mayusculas():
    candidate = _one(_source([_file("03 - Airbag.FLAC")]))
    assert candidate.title == "Airbag"
    assert candidate.ext == ".flac"


def test_track_candidates_quita_numero_y_lee_artista_de_la_carpeta():
    candidate = _one(_source([_file("03 - Subterranean.flac")]))
    assert candidate.title == "Subterranean"
    assert candidate.artist == "@@share Radiohead OK Computer"


def test_track_candidates_rellena_todos_los_campos():
    file = _file("01 - Airbag.mp3", duration=284, bitrate=320, size=999)
    candidate = _one(_source([file], speed=500, queue=2, free=True))
    assert candidate.source == SOURCE_SOULSEEK
    assert candidate.url == f"slsk://ana/{FOLDER}\\01 - Airbag.mp3"
    assert candidate.duration == 284
    assert candidate.user == "ana"
    assert candidate.remote_path == f"{FOLDER}\\01 - Airbag.mp3"
    assert candidate.size == 999
    assert candidate.ext == ".mp3"
    assert candidate.bitrate == 320
    assert candidate.free is True
    assert candidate.speed == 500
    assert candidate.queue == 2


def test_track_candidates_sin_duracion_da_cero():
    assert _one(_source([_file("Airbag.flac", duration=0)])).duration == 0


def test_track_candidates_varias_fuentes_y_ninguna():
    first = _source([_file("A.flac")], user="ana")
    second = _source([_file("B.mp3")], user="luis")
    assert [c.user for c in track_candidates([first, second])] == ["ana", "luis"]
    assert track_candidates([]) == []


def test_classify_seguro_con_titulo_artista_en_ruta_y_duracion():
    candidate = _one(_source([_file("03 - Airbag.flac", duration=202)]))
    assert classify(candidate, "Radiohead", "Airbag", 200.0).level == LEVEL_SURE


def test_classify_a_mas_de_tres_segundos_es_dudoso():
    candidate = _one(_source([_file("03 - Airbag.flac", duration=204)]))
    assert classify(candidate, "Radiohead", "Airbag", 200.0).level == LEVEL_DOUBT


def test_classify_sin_duracion_es_dudoso():
    candidate = _one(_source([_file("03 - Airbag.flac", duration=0)]))
    assert classify(candidate, "Radiohead", "Airbag", 200.0).level == LEVEL_DOUBT


@pytest.mark.parametrize("quality", [QUALITY_FLAC_PREFERRED, QUALITY_FLAC_ONLY])
def test_rank_track_flac_antes_que_mp3_320(quality):
    mp3 = _source([_file("Airbag.mp3", bitrate=320)], user="mp3", free=True, speed=5_000_000)
    flac = _source([_file("Airbag.flac")], user="flac", free=False, queue=50)
    ranked = rank_track([mp3, flac], "Radiohead", "Airbag", 200.0, quality)
    assert [match.candidate.user for match in ranked] == ["flac", "mp3"]


def test_rank_track_cualquiera_manda_la_velocidad():
    slow = _source([_file("Airbag.flac")], user="lento", free=False, speed=1000)
    fast = _source([_file("Airbag.mp3", bitrate=128)], user="rapido", free=False, speed=2_000_000)
    ranked = rank_track([slow, fast], "Radiohead", "Airbag", 200.0, QUALITY_ANY)
    assert [match.candidate.user for match in ranked] == ["rapido", "lento"]


@pytest.mark.parametrize(
    ("name", "bitrate", "expected"),
    [
        ("Airbag.flac", 0, 40),
        ("Airbag.mp3", 320, 30),
        ("Airbag.mp3", 256, 20),
        ("Airbag.mp3", 192, 10),
    ],
)
def test_rank_track_puntos_de_calidad(name, bitrate, expected):
    source = _source([_file(name, bitrate=bitrate)], free=False)
    base = rank_track([source], "Radiohead", "Airbag", 200.0, QUALITY_ANY)[0].score
    score = rank_track([source], "Radiohead", "Airbag", 200.0, QUALITY_FLAC_PREFERRED)[0].score
    assert score - base == pytest.approx(expected)


@pytest.mark.parametrize(
    ("free", "speed", "queue", "expected"),
    [
        (True, 0, 0, 3.0),
        (False, 500_000, 0, 1.5),
        (False, 9_000_000, 0, 3.0),
        (False, 0, 5, -0.5),
        (False, 0, 100, -3.0),
    ],
)
def test_rank_track_puntos_de_par(free, speed, queue, expected):
    file = _file("Airbag.flac")
    base = _source([file], free=False)
    peer = _source([file], free=free, speed=speed, queue=queue)
    base_score = rank_track([base], "Radiohead", "Airbag", 200.0, QUALITY_ANY)[0].score
    score = rank_track([peer], "Radiohead", "Airbag", 200.0, QUALITY_ANY)[0].score
    assert score - base_score == pytest.approx(expected)


def test_rank_track_descarta_lo_que_no_casa():
    source = _source([_file("Otra cosa.flac")])
    assert rank_track([source], "Radiohead", "Airbag", 200.0, QUALITY_ANY) == []


TRACKS = [("Radiohead", "Airbag", 200.0), ("Radiohead", "Lucky", 250.0)]


def _album_source(user, names, folder=FOLDER, duration=None):
    files = [
        _file(name, folder=folder, duration=duration if duration is not None else seconds)
        for name, seconds in names
    ]
    return _source(files, user=user, folder=folder)


COMPLETE = [("01 - Airbag.flac", 200), ("02 - Lucky.flac", 250)]


def test_rank_album_elige_la_carpeta_con_mas_seguras_aunque_no_sea_la_primera():
    partial = _album_source("parcial", [("01 - Airbag.flac", 200)])
    complete = _album_source("completa", COMPLETE)
    result = rank_album([partial, complete], TRACKS, QUALITY_FLAC_PREFERRED)
    assert [matches[0].candidate.user for matches in result] == ["completa", "completa"]


def test_rank_album_no_reparte_pistas_y_deja_alternativas_detras():
    partial = _album_source("parcial", [("01 - Airbag.flac", 200)])
    complete = _album_source("completa", COMPLETE)
    result = rank_album([partial, complete], TRACKS, QUALITY_FLAC_PREFERRED)
    assert [match.candidate.user for match in result[0]] == ["completa", "parcial"]
    assert [match.candidate.user for match in result[1]] == ["completa"]


def test_rank_album_penaliza_las_alternativas_por_posicion():
    first = _album_source("uno", COMPLETE)
    second = _album_source("dos", COMPLETE)
    third = _album_source("tres", COMPLETE)
    result = rank_album([first, second, third], TRACKS, QUALITY_FLAC_PREFERRED)
    scores = [match.score for match in result[0]]
    assert scores[1] == pytest.approx(scores[0] - ALBUM_SOURCE_PENALTY)
    assert scores[2] == pytest.approx(scores[0] - 2 * ALBUM_SOURCE_PENALTY)


def test_rank_album_a_igualdad_gana_la_primera():
    first = _album_source("uno", COMPLETE)
    second = _album_source("dos", COMPLETE)
    result = rank_album([first, second], TRACKS, QUALITY_FLAC_PREFERRED)
    assert result[0][0].candidate.user == "uno"


def test_rank_album_cuenta_seguras_no_coincidencias():
    doubtful = _album_source("dudosa", COMPLETE, duration=0)
    partial_sure = _album_source("segura", [("01 - Airbag.flac", 200)])
    result = rank_album([doubtful, partial_sure], TRACKS, QUALITY_FLAC_PREFERRED)
    assert result[0][0].candidate.user == "segura"
    assert result[1][0].candidate.user == "dudosa"


def test_rank_album_solo_mira_las_primeras_fuentes():
    filler = [_album_source(f"u{i}", [("01 - Airbag.flac", 200)]) for i in range(MAX_ALBUM_SOURCES)]
    late = _album_source("tarde", COMPLETE)
    result = rank_album([*filler, late], TRACKS, QUALITY_FLAC_PREFERRED)
    users = {match.candidate.user for matches in result for match in matches}
    assert "tarde" not in users
    assert len(result[0]) == MAX_ALBUM_SOURCES


def test_rank_album_pista_sin_coincidencias_da_lista_vacia():
    source = _album_source("ana", [("01 - Airbag.flac", 200)])
    result = rank_album([source], TRACKS, QUALITY_FLAC_PREFERRED)
    assert result[1] == []


def test_rank_album_sin_fuentes():
    assert rank_album([], TRACKS, QUALITY_FLAC_PREFERRED) == [[], []]
